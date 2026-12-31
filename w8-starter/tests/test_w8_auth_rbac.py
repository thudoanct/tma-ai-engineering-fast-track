"""Test Patch 02-03 Tuần 8: JWT, phiên thu hồi, khóa đăng nhập,
phân quyền vai trò/project/trạng thái, tách người tạo/người duyệt.

Bản giả toàn bộ như test_w7_security: không cần OpenAI/Docker.
"""
import json
import time

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services.auth import (
    DEMO_USERS,
    create_access_token,
    hash_password,
    load_jwt_secret,
    load_users,
    verify_access_token,
    verify_password,
)
from tests.test_w7_security import CREATE, FakeJira, login_headers


def make_client(tmp_path, manifest, **kwargs):
    app = create_app(db_path=tmp_path / "reports.db", jira=FakeJira(),
                     llm_fn=lambda ev: "LLM draft",
                     manifest_path=manifest, **kwargs)
    return TestClient(app)


def login(client, username, password=None):
    return client.post("/auth/login", json={
        "username": username,
        "password": password or DEMO_USERS[username]["password"]})


# --- Patch 02: đăng nhập, JWT, làm mới xoay vòng, thu hồi, khóa ---

def test_demo_accounts_cover_required_roles():
    assert set(DEMO_USERS) >= {
        "pm-alpha", "pm-alpha-2", "viewer-alpha", "stakeholder-alpha",
        "pm-beta", "pm-gamma", "admin"}
    assert DEMO_USERS["pm-alpha-2"]["role"] == "pm"
    assert DEMO_USERS["admin"]["role"] == "admin"


def test_login_success_jwt_shape_and_me_session(tmp_path, manifest):
    client = make_client(tmp_path, manifest)
    r = login(client, "pm-alpha")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["token_type"] == "bearer"
    assert body["expires_in"] == 900  # mã truy cập ngắn hạn 15 phút
    assert body["access_token"].count(".") == 2  # JWT header.payload.ký
    assert body["refresh_token"] and body["refresh_expires_at"]
    assert body["user"] == {"user": "pm-alpha", "role": "pm",
                            "projects": ["ALPHA"], "mfa_enabled": False}
    headers = {"Authorization": f"Bearer {body['access_token']}"}
    me = client.get("/me", headers=headers).json()
    assert me["user"] == "pm-alpha" and me["session_id"]
    assert 0 < me["access_expires_in_seconds"] <= 900
    # Mật khẩu không xuất hiện trong phản hồi.
    assert DEMO_USERS["pm-alpha"]["password"] not in r.text


def test_login_wrong_password_and_unknown_user_generic_401(tmp_path, manifest):
    client = make_client(tmp_path, manifest)
    r = login(client, "pm-alpha", "sai-mat-khau")
    assert r.status_code == 401
    r2 = client.post("/auth/login", json={
        "username": "khong-ton-tai", "password": "bat-ky"})
    assert r2.status_code == 401
    # Cùng thông điệp, không lộ tài khoản nào tồn tại.
    assert r.json()["detail"] == r2.json()["detail"]


def test_static_demo_token_no_longer_works(tmp_path, manifest):
    client = make_client(tmp_path, manifest)
    for token in ("pm-alpha-token-demo", "viewer-alpha-token-demo",
                  "stakeholder-alpha-token-demo", "pm-beta-token-demo"):
        r = client.get("/me", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 401, token


def test_tampered_and_expired_jwt_rejected(tmp_path, manifest):
    client = make_client(tmp_path, manifest, access_ttl_seconds=60)
    token = login(client, "pm-alpha").json()["access_token"]
    head, payload, signature = token.split(".")
    tampered = f"{head}.{payload}.{'A' * len(signature)}"
    assert client.get("/me", headers={
        "Authorization": f"Bearer {tampered}"}).status_code == 401
    # JWT hết hạn: ký với thời điểm quá khứ bằng chính hàm tạo mã.
    accounts, _ = load_users(None)
    secret, _ = load_jwt_secret(None)
    expired, _ = create_access_token(
        accounts["pm-alpha"], secret, session_id="phien-cu",
        ttl_seconds=60, now=int(time.time()) - 3600)
    with pytest.raises(Exception):
        verify_access_token(expired, secret)
    assert client.get("/me", headers={
        "Authorization": f"Bearer {expired}"}).status_code == 401


def test_refresh_rotates_and_old_refresh_reuse_revokes(tmp_path, manifest):
    client = make_client(tmp_path, manifest)
    body = login(client, "pm-alpha").json()
    r = client.post("/auth/refresh",
                    json={"refresh_token": body["refresh_token"]})
    assert r.status_code == 200, r.text
    rotated = r.json()
    assert rotated["refresh_token"] != body["refresh_token"]
    assert rotated["access_token"] != body["access_token"]
    headers = {"Authorization": f"Bearer {rotated['access_token']}"}
    assert client.get("/me", headers=headers).status_code == 200
    # Dùng lại mã làm mới cũ: bị chặn và cả phiên bị thu hồi.
    reuse = client.post("/auth/refresh",
                        json={"refresh_token": body["refresh_token"]})
    assert reuse.status_code == 401
    assert client.get("/me", headers=headers).status_code == 401
    assert client.post("/auth/refresh", json={
        "refresh_token": rotated["refresh_token"]}).status_code == 401


def test_logout_revokes_immediately_and_logout_all(tmp_path, manifest):
    client = make_client(tmp_path, manifest)
    first = login(client, "pm-alpha").json()
    second = login(client, "pm-alpha").json()
    h1 = {"Authorization": f"Bearer {first['access_token']}"}
    h2 = {"Authorization": f"Bearer {second['access_token']}"}
    assert client.post("/auth/logout", headers=h1).status_code == 200
    # Mã truy cập chưa hết hạn nhưng phiên đã thu hồi -> 401 ngay.
    assert client.get("/me", headers=h1).status_code == 401
    assert client.get("/me", headers=h2).status_code == 200
    sessions = client.get("/auth/sessions", headers=h2).json()["sessions"]
    assert len(sessions) == 1 and sessions[0]["current"] is True
    r = client.post("/auth/logout-all", headers=h2)
    assert r.status_code == 200 and r.json()["revoked_sessions"] == 1
    assert client.get("/me", headers=h2).status_code == 401
    assert client.post("/auth/refresh", json={
        "refresh_token": second["refresh_token"]}).status_code == 401


def test_revoke_one_other_session(tmp_path, manifest):
    client = make_client(tmp_path, manifest)
    first = login(client, "viewer-alpha").json()
    second = login(client, "viewer-alpha").json()
    h2 = {"Authorization": f"Bearer {second['access_token']}"}
    sessions = client.get("/auth/sessions", headers=h2).json()["sessions"]
    other = next(s for s in sessions if not s["current"])
    r = client.delete(f"/auth/sessions/{other['id']}", headers=h2)
    assert r.status_code == 200
    h1 = {"Authorization": f"Bearer {first['access_token']}"}
    assert client.get("/me", headers=h1).status_code == 401
    assert client.get("/me", headers=h2).status_code == 200
    # Không thu hồi được phiên của người khác.
    pm = login_headers(client, "pm-alpha")
    mine = client.get("/auth/sessions", headers=h2).json()["sessions"]
    assert client.delete(f"/auth/sessions/{mine[0]['id']}",
                         headers=pm).status_code == 404


def test_login_lockout_after_repeated_failures(tmp_path, manifest):
    client = make_client(tmp_path, manifest, max_failed_logins=3,
                         lock_seconds=300)
    for _ in range(2):
        assert login(client, "pm-beta", "sai").status_code == 401
    assert login(client, "pm-beta", "sai").status_code == 429
    # Đúng mật khẩu cũng bị khóa tạm thời.
    r = login(client, "pm-beta")
    assert r.status_code == 429 and "khóa" in r.json()["detail"]
    # Tài khoản khác không bị ảnh hưởng.
    assert login(client, "pm-alpha").status_code == 200


def test_refresh_token_stored_hashed_only(tmp_path, manifest):
    client = make_client(tmp_path, manifest)
    body = login(client, "pm-alpha").json()
    store = client.app.state.store
    session = store.get_session(
        client.get("/me", headers={
            "Authorization": f"Bearer {body['access_token']}"}
        ).json()["session_id"])
    assert session["refresh_hash"] != body["refresh_token"]
    assert body["refresh_token"] not in json.dumps(session)
    assert len(session["refresh_hash"]) == 64  # SHA-256 hex


def test_password_hash_roundtrip_and_env_users_override_demo(
        tmp_path, manifest, monkeypatch):
    stored = hash_password("mat-khau-rieng")
    assert stored.startswith("pbkdf2_sha256$")
    assert verify_password("mat-khau-rieng", stored)
    assert not verify_password("sai", stored)
    # AUTH_USERS_JSON + JWT_SECRET đã đặt: demo không dùng được nữa.
    monkeypatch.setenv("AUTH_USERS_JSON", json.dumps({
        "pm-alpha": {"password": "mat-khau-staging-rieng",
                     "role": "pm", "projects": ["ALPHA"]}}))
    monkeypatch.setenv("JWT_SECRET", "bi-mat-staging-du-dai-123456")
    client = make_client(tmp_path, manifest)
    assert login(client, "pm-alpha").status_code == 401  # mật khẩu demo
    assert login(client, "admin", "Demo@Admin1").status_code == 401
    r = client.post("/auth/login", json={
        "username": "pm-alpha", "password": "mat-khau-staging-rieng"})
    assert r.status_code == 200
    config = client.get("/auth/config").json()
    assert config == {"demo_mode": False, "demo_accounts": [],
                      "sso_enabled": False, "mfa_supported": True}


def test_staging_without_env_secrets_refuses_demo(monkeypatch):
    monkeypatch.setenv("APP_ENV", "staging")
    monkeypatch.delenv("AUTH_USERS_JSON", raising=False)
    monkeypatch.delenv("JWT_SECRET", raising=False)
    with pytest.raises(RuntimeError):
        load_users(None)
    with pytest.raises(RuntimeError):
        load_jwt_secret(None)


def test_demo_config_lists_local_accounts(tmp_path, manifest, monkeypatch):
    monkeypatch.delenv("AUTH_USERS_JSON", raising=False)
    monkeypatch.delenv("JWT_SECRET", raising=False)
    monkeypatch.delenv("APP_ENV", raising=False)
    client = make_client(tmp_path, manifest)
    config = client.get("/auth/config").json()
    assert config["demo_mode"] is True
    names = {a["username"] for a in config["demo_accounts"]}
    assert names >= {"pm-alpha", "pm-alpha-2", "admin"}


# --- Patch 03: phân quyền vai trò/project/trạng thái ở máy chủ ---

def _create_submit(client, pm):
    rid = client.post("/reports", json=CREATE, headers=pm).json()["id"]
    assert client.post(f"/reports/{rid}/submit",
                       headers=pm).status_code == 200
    return rid


def test_creator_cannot_approve_or_reject_own_report(tmp_path, manifest):
    client = make_client(tmp_path, manifest)
    pm = login_headers(client, "pm-alpha")
    pm2 = login_headers(client, "pm-alpha-2")
    rid = _create_submit(client, pm)
    r = client.post(f"/reports/{rid}/approve", json={}, headers=pm)
    assert r.status_code == 403 and "không tự duyệt" in r.json()["detail"]
    r = client.post(f"/reports/{rid}/reject",
                    json={"reason": "tự từ chối"}, headers=pm)
    assert r.status_code == 403
    got = client.get(f"/reports/{rid}", headers=pm).json()
    assert got["status"] == "awaiting_review"
    actions = [a["action"] for a in got["audit"]]
    assert "approve_blocked_self" in actions
    assert "reject_blocked_self" in actions
    # PM khác duyệt được, người tạo gửi sau duyệt.
    assert client.post(f"/reports/{rid}/approve", json={},
                       headers=pm2).status_code == 200
    assert client.post(f"/reports/{rid}/send",
                       headers=pm).status_code == 200


def test_admin_also_cannot_self_approve(tmp_path, manifest):
    client = make_client(tmp_path, manifest)
    admin = login_headers(client, "admin")
    pm = login_headers(client, "pm-alpha")
    rid = _create_submit(client, admin)
    assert client.post(f"/reports/{rid}/approve", json={},
                       headers=admin).status_code == 403
    assert client.post(f"/reports/{rid}/approve", json={},
                       headers=pm).status_code == 200


def test_role_matrix_viewer_stakeholder_pm_admin(tmp_path, manifest):
    client = make_client(tmp_path, manifest)
    pm = login_headers(client, "pm-alpha")
    pm2 = login_headers(client, "pm-alpha-2")
    viewer = login_headers(client, "viewer-alpha")
    stakeholder = login_headers(client, "stakeholder-alpha")
    admin = login_headers(client, "admin")
    rid = client.post("/reports", json=CREATE, headers=pm).json()["id"]
    # Nhân viên: xem + bình luận, không tạo/trình/duyệt/gửi/hỏi? hỏi được.
    assert client.get(f"/reports/{rid}", headers=viewer).status_code == 200
    assert client.post(f"/reports/{rid}/comments", headers=viewer,
                       json={"body": "Đã xem."}).status_code == 201
    for path, body in (("/reports", CREATE),
                       (f"/reports/{rid}/submit", None),
                       (f"/reports/{rid}/approve", {}),
                       (f"/reports/{rid}/send", None),
                       (f"/reports/{rid}/refresh", None)):
        assert client.post(path, json=body,
                           headers=viewer).status_code == 403, path
    assert client.post("/ask", headers=viewer, json={
        "project_id": "ALPHA",
        "question": "UAT sign-off deadline là khi nào?"}).status_code == 200
    # Bên liên quan: chỉ bản đã gửi, không hỏi tài liệu/gọi tool.
    assert client.get(f"/reports/{rid}",
                      headers=stakeholder).status_code == 403
    assert client.post("/ask", headers=stakeholder, json={
        "project_id": "ALPHA", "question": "UAT?"}).status_code == 403
    assert client.post("/tools/execute", headers=stakeholder, json={
        "tool": "get_sprint_issues",
        "arguments": {"project_id": "ALPHA", "sprint_id": 12}}
    ).status_code == 403
    client.post(f"/reports/{rid}/submit", headers=pm)
    client.post(f"/reports/{rid}/approve", json={}, headers=pm2)
    client.post(f"/reports/{rid}/send", headers=pm)
    assert client.get(f"/reports/{rid}",
                      headers=stakeholder).status_code == 200
    # Quản trị: xem mọi project, danh sách tài khoản; PM thường không.
    assert client.get("/reports?project_id=BETA",
                      headers=admin).status_code == 200
    users = client.get("/users", headers=admin)
    assert users.status_code == 200
    assert {u["user"] for u in users.json()["users"]} >= {
        "pm-alpha", "pm-alpha-2", "admin"}
    assert "password" not in users.text
    assert client.get("/users", headers=pm).status_code == 403
    assert client.get("/metrics", headers=viewer).status_code == 403
    assert client.get("/metrics", headers=admin).status_code == 200


def test_cross_project_and_export_no_leak(tmp_path, manifest):
    client = make_client(tmp_path, manifest)
    pm = login_headers(client, "pm-alpha")
    pm_beta = login_headers(client, "pm-beta")
    rid = _create_submit(client, pm)
    for method, path, body in (
            ("GET", f"/reports/{rid}", None),
            ("POST", f"/reports/{rid}/approve", {}),
            ("POST", f"/reports/{rid}/comments", {"body": "x"}),
            ("POST", "/ask", {"project_id": "ALPHA", "question": "UAT?"})):
        r = client.request(method, path, json=body, headers=pm_beta)
        assert r.status_code == 403, (method, path, r.text)
        assert "ALPHA-103" not in r.text
    exported = client.get("/reports/export.xlsx", headers=pm_beta)
    assert exported.status_code == 200
    assert rid.encode() not in exported.content


def test_bulk_approve_blocks_own_reports(tmp_path, manifest):
    client = make_client(tmp_path, manifest)
    pm = login_headers(client, "pm-alpha")
    pm2 = login_headers(client, "pm-alpha-2")
    own = _create_submit(client, pm)
    other = _create_submit(client, pm2)
    r = client.post("/reports/bulk-approve", headers=pm,
                    json={"report_ids": [own, other]})
    assert r.status_code == 200
    results = {x["id"]: x for x in r.json()["results"]}
    assert results[own]["ok"] is False
    assert "không tự duyệt" in results[own]["error"]
    assert results[other]["ok"] is True
    assert r.json()["approved"] == 1


def test_state_gate_still_enforced_for_other_pm(tmp_path, manifest):
    client = make_client(tmp_path, manifest)
    pm = login_headers(client, "pm-alpha")
    pm2 = login_headers(client, "pm-alpha-2")
    rid = client.post("/reports", json=CREATE, headers=pm).json()["id"]
    # Chưa trình duyệt: PM khác cũng không duyệt/gửi được (409).
    assert client.post(f"/reports/{rid}/approve", json={},
                       headers=pm2).status_code == 409
    assert client.post(f"/reports/{rid}/send",
                       headers=pm2).status_code == 409
    client.post(f"/reports/{rid}/submit", headers=pm)
    assert client.post(f"/reports/{rid}/send",
                       headers=pm2).status_code == 409
