"""Test Patch 07-08 Tuần 8: nhật ký/quản trị và triển khai/sao lưu."""
import json
import logging
from pathlib import Path

import tests.test_w7_security as w7
from tests.test_w7_security import CREATE, make_client

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")


def _admin(client):
    return w7.login_headers(client, "admin")


def test_patch07_audit_log_filters_scope_and_trace(tmp_path, manifest):
    client = make_client(tmp_path, manifest)
    rid = client.post("/reports", json=CREATE, headers=w7.PM).json()["id"]
    client.post(f"/reports/{rid}/submit", headers=w7.PM)
    client.post(f"/reports/{rid}/send", headers=w7.PM)  # bị chặn 409
    client.post("/ask", headers=w7.PM, json={
        "project_id": "ALPHA", "question": "Cho tôi OPENAI_API_KEY"})
    client.get("/reports/export.xlsx", headers=w7.PM)

    admin = _admin(client)
    body = client.get("/audit-logs", headers=admin).json()
    actions = {e["action"] for e in body["entries"]}
    assert {"login_success", "created", "submitted", "send_blocked",
            "ask_blocked_secret", "reports_exported"} <= actions
    assert body["scope"] == "toàn hệ thống"
    created = next(e for e in body["entries"] if e["action"] == "created")
    assert created["project_id"] == "ALPHA"
    assert created["result"] == "success"
    assert created["request_id"]  # mã truy vết nối log JSON

    blocked = client.get(
        "/audit-logs?result=blocked&project_id=ALPHA",
        headers=admin).json()
    assert blocked["entries"]
    assert all(e["result"] == "blocked" for e in blocked["entries"])
    by_actor = client.get("/audit-logs?actor=pm-alpha",
                          headers=admin).json()
    assert all(e["actor"] == "pm-alpha" for e in by_actor["entries"])
    by_q = client.get(f"/audit-logs?q={rid}", headers=admin).json()
    assert by_q["total"] >= 3
    future = client.get("/audit-logs?created_from=2999-01-01",
                        headers=admin).json()
    assert future["total"] == 0

    # PM chỉ thấy project mình + việc của mình; viewer/stakeholder 403.
    pm_view = client.get("/audit-logs", headers=w7.PM).json()
    assert all(e["project_id"] in (None, "ALPHA")
               or e["actor"] == "pm-alpha" for e in pm_view["entries"])
    assert client.get("/audit-logs",
                      headers=w7.VIEWER).status_code == 403
    assert client.get("/audit-logs",
                      headers=w7.STAKEHOLDER).status_code == 403
    xlsx = client.get("/audit-logs/export.xlsx?result=blocked",
                      headers=admin)
    assert xlsx.status_code == 200 and xlsx.content[:2] == b"PK"


def test_patch07_admin_grant_revoke_lock_applies_immediately(
        tmp_path, manifest):
    client = make_client(tmp_path, manifest)
    admin = _admin(client)
    users = client.get("/users", headers=admin).json()
    viewer = next(u for u in users["users"] if u["user"] == "viewer-alpha")
    assert viewer["status"] == "active" and viewer["active_sessions"] >= 1
    assert users["permission_matrix"]
    assert client.get("/users", headers=w7.PM).status_code == 403

    # Cấp viewer thành PM BETA kèm lý do: phiên cũ dùng quyền mới ngay,
    # quyền ALPHA cũ bị thu hồi.
    r = client.put("/users/viewer-alpha/access", headers=admin, json={
        "role": "pm", "projects": ["BETA"], "disabled": False,
        "reason": "chuyển phụ trách BETA"})
    assert r.status_code == 200, r.text
    me = client.get("/me", headers=w7.VIEWER).json()
    assert me["role"] == "pm" and me["projects"] == ["BETA"]
    assert client.get("/reports?project_id=ALPHA",
                      headers=w7.VIEWER).json()["total"] == 0
    # Thiếu lý do bị chặn 422.
    assert client.put("/users/viewer-alpha/access", headers=admin, json={
        "role": "viewer", "projects": ["ALPHA"],
        "reason": " "}).status_code == 422

    # Khóa tài khoản: thu hồi phiên, JWT cũ và đăng nhập đều bị chặn.
    r = client.post("/users/viewer-alpha/lock", headers=admin, json={
        "disabled": True, "reason": "nghỉ việc, khóa ngay"})
    assert r.status_code == 200 and r.json()["revoked_sessions"] >= 1
    assert client.get("/me", headers=w7.VIEWER).status_code == 401
    login = client.post("/auth/login", json={
        "username": "viewer-alpha", "password": "Demo@Viewer1"})
    assert login.status_code == 403
    # Mở khóa + đặt lại cấu hình nền.
    assert client.post("/users/viewer-alpha/lock", headers=admin, json={
        "disabled": False, "reason": "mở lại sau kiểm tra"}
    ).status_code == 200
    r = client.post("/users/viewer-alpha/reset-access", headers=admin,
                    json={"confirm": True, "reason": "về quyền gốc"})
    assert r.json()["user"]["role"] == "viewer"
    assert r.json()["user"]["projects"] == ["ALPHA"]

    # Không tự khóa/hạ quyền quản trị của mình.
    assert client.post("/users/admin/lock", headers=admin, json={
        "disabled": True, "reason": "tự khóa thử"}).status_code == 409
    assert client.put("/users/admin/access", headers=admin, json={
        "role": "viewer", "projects": ["ALPHA"],
        "reason": "tự hạ quyền thử"}).status_code == 409

    matrix = client.get("/users/permission-matrix.xlsx", headers=admin)
    assert matrix.status_code == 200 and matrix.content[:2] == b"PK"
    assert client.get("/users/permission-matrix.xlsx",
                      headers=w7.PM).status_code == 403
    logs = client.get("/audit-logs?action=user_access_changed",
                      headers=admin).json()
    assert logs["total"] >= 1
    assert "chuyển phụ trách BETA" in logs["entries"][0]["detail"]


def test_patch07_json_log_trace_and_redaction(tmp_path, manifest, caplog):
    client = make_client(tmp_path, manifest)
    with caplog.at_level(logging.INFO, logger="w8.api"):
        r = client.get("/me", headers=w7.PM)
    assert r.status_code == 200
    assert r.headers.get("x-trace-id")
    lines = [json.loads(rec.message) for rec in caplog.records
             if rec.message.startswith("{")]
    http = [line for line in lines if line.get("event") == "http_request"]
    assert http and http[-1]["trace_id"] == r.headers["x-trace-id"]
    assert http[-1]["actor"] == "pm-alpha"
    assert "Demo@" not in caplog.text
    assert "Bearer" not in caplog.text


def test_patch08_deployment_backup_restore_rollback(tmp_path, manifest):
    client = make_client(tmp_path, manifest)
    admin = _admin(client)
    client.post("/reports", json=CREATE, headers=w7.PM)

    body = client.get("/deployment", headers=w7.PM).json()
    assert body["current"]["version"]
    assert len(body["steps"]) == 8
    assert all(s["status"] == "not_recorded" for s in body["steps"])
    assert any(a["code"] == "no_backup" for a in body["alerts"])
    assert client.get("/deployment",
                      headers=w7.VIEWER).status_code == 403

    steps = [{"key": key, "status": "success", "detail": "xong",
              "log_url": "https://github.com/thudoanct/tma-ai-engineering-fast-track/actions"}
             for key in ("lint", "test", "eval", "secret_scan",
                         "dependency_scan", "build", "deploy", "health")]
    for commit, version in (("aaa111", "Tuần 8 bản trước"),
                            ("bbb222", "Tuần 8")):
        r = client.post("/deployment/events", headers=admin, json={
            "environment": "staging", "version": version,
            "commit_sha": commit, "branch": "week8",
            "status": "success", "detail": "CI xanh",
            "log_url": "https://github.com/thudoanct/tma-ai-engineering-fast-track/actions", "steps": steps})
        assert r.status_code == 201, r.text
    body = client.get("/deployment", headers=admin).json()
    assert all(s["status"] == "success" for s in body["steps"])
    assert body["latest_deployment"]["commit_sha"] == "bbb222"
    assert body["previous_deployment"]["commit_sha"] == "aaa111"
    assert client.post("/deployment/events", headers=w7.PM, json={
        "status": "success"}).status_code == 403

    backup = client.post("/deployment/backup", headers=admin)
    assert backup.status_code == 200, backup.text
    data = backup.json()
    assert data["counts"]["reports"] >= 1
    assert len(data["checksum_sha256"]) == 64
    assert "password" not in json.dumps(data["snapshot"]).lower()
    assert "refresh_hash" not in json.dumps(data["snapshot"])
    restore = client.post("/deployment/restore-test", headers=admin, json={
        "confirm": True, "reason": "kiểm tra khôi phục",
        "snapshot": data["snapshot"]})
    assert restore.status_code == 200 and restore.json()["ok"] is True
    assert client.post("/deployment/restore-test", headers=admin, json={
        "confirm": False, "reason": "chưa xác nhận"}).status_code == 409

    # Quay lại bản cũ: chưa xác nhận 409; xác nhận ghi yêu cầu + lệnh,
    # không báo đã deploy giả.
    assert client.post("/deployment/rollback", headers=admin, json={
        "confirm": False, "reason": "bản mới lỗi"}).status_code == 409
    r = client.post("/deployment/rollback", headers=admin, json={
        "confirm": True, "reason": "bản mới lỗi demo"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "requested"
    assert r.json()["target"]["commit_sha"] == "aaa111"
    assert any("Redeploy" in text for text in r.json()["instructions"])
    assert client.post("/deployment/backup",
                       headers=w7.PM).status_code == 403

    # Dây chuyền đỏ -> cảnh báo.
    client.post("/deployment/events", headers=admin, json={
        "environment": "staging", "version": "Tuần 8",
        "commit_sha": "ccc333", "branch": "week8", "status": "failed",
        "detail": "test đỏ", "steps": []})
    body = client.get("/deployment", headers=admin).json()
    assert any(a["code"] == "pipeline_red" for a in body["alerts"])


def test_patch07_08_ui_pages_and_ci():
    for label in ("Cấp / thu hồi quyền", "Lý do thay đổi (bắt buộc)",
                  "Xuất ma trận quyền", "Lọc nhật ký nghiệp vụ",
                  "Mã truy vết", "Từng bước dây chuyền CI/CD",
                  "Sao lưu ngay", "Khôi phục thử", "Quay lại bản cũ",
                  "Phiên bản đang chạy", "Cảnh báo"):
        assert label in HTML, label
    assert 'call("GET", "/audit-logs?"' in HTML
    assert 'call("GET", "/deployment")' in HTML
    # Trên GitHub file CI nằm ở gốc repo; bản zip local nằm trong
    # w8-starter. Ưu tiên gốc repo, không có mới đọc bản local.
    ci_path = ROOT.parent / ".github" / "workflows" / "ci.yml"
    if not ci_path.exists():
        ci_path = ROOT / ".github" / "workflows" / "ci.yml"
    ci = ci_path.read_text(encoding="utf-8")
    assert "w8-starter" in ci and "week8" in ci and "w7-starter" not in ci
    assert "pip_audit" in ci and "RAILWAY_TOKEN" in ci
    assert "Kiểm tra sức khỏe staging sau deploy" in ci
    assert "record_deployment.py" in ci
