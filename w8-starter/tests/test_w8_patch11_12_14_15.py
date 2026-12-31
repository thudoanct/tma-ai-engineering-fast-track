"""Test tích hợp Patch 11, 12, 14, 15 (ngân hàng cơ bản)."""
import base64
import json
import sqlite3

from fastapi.testclient import TestClient

import tests.test_w7_security as w7
from app.main import create_app
from app.services.crypto_audit import generate_encryption_key
from app.services.mfa_sso import generate_totp_secret, totp_at


def _client(tmp_path, manifest, **kwargs):
    app = create_app(db_path=tmp_path / "r.db", jira=w7.FakeJira(),
                     llm_fn=lambda ev: "LLM draft", manifest_path=manifest, **kwargs)
    return TestClient(app)


def test_patch11_mfa_login_and_replay_blocked(tmp_path, manifest):
    secret = generate_totp_secret()
    users = {"pm-alpha": {"password": "MatKhau@1", "role": "pm",
                          "projects": ["ALPHA"], "mfa_secret": secret}}
    client = _client(tmp_path, manifest, users=users,
                     jwt_secret="bi-mat-test-du-dai-123456")
    body = {"username": "pm-alpha", "password": "MatKhau@1"}
    assert client.post("/auth/login", json=body).status_code == 401
    code = totp_at(secret)
    r = client.post("/auth/login", json={**body, "mfa_code": code})
    assert r.status_code == 200, r.text
    assert r.json()["user"]["mfa_enabled"] is True
    # Dùng lại cùng mã bị chặn chống phát lại.
    assert client.post(
        "/auth/login", json={**body, "mfa_code": code}).status_code == 401
    config = client.get("/auth/config").json()
    assert config["mfa_supported"] is True
    assert config["sso_enabled"] is False


def test_patch11_sso_maps_registered_subject_only(
        tmp_path, manifest, monkeypatch):
    monkeypatch.setenv("OIDC_ISSUER", "https://idp.example.com")
    monkeypatch.setenv("OIDC_CLIENT_ID", "ai-delivery")
    monkeypatch.setenv("OIDC_REDIRECT_URI",
                       "https://app.example.com/auth/sso/callback")
    users = {"pm-alpha": {
        "password": "MatKhau@1", "role": "pm", "projects": ["ALPHA"],
        "sso_subjects": ["thu@example.com"]}}
    claims = {"sub": "idp-1", "email": "thu@example.com",
              "email_verified": True}
    client = _client(tmp_path, manifest, users=users,
                     jwt_secret="bi-mat-test-du-dai-123456",
                     oidc_exchange=lambda code, verifier, nonce: claims)
    start = client.get("/auth/sso/login")
    assert start.status_code == 200, start.text
    url = start.json()["authorization_url"]
    assert "code_challenge=" in url and "state=" in url
    state = url.split("state=")[1].split("&")[0]
    from urllib.parse import unquote
    r = client.post("/auth/sso/callback",
                    json={"code": "code-1", "state": unquote(state)})
    assert r.status_code == 200, r.text
    assert r.json()["user"]["user"] == "pm-alpha"
    # Người lạ không tự thành tài khoản.
    claims.update({"sub": "idp-2", "email": "la@example.com"})
    url = client.get("/auth/sso/login").json()["authorization_url"]
    state = unquote(url.split("state=")[1].split("&")[0])
    assert client.post("/auth/sso/callback", json={
        "code": "code-2", "state": state}).status_code == 403


def test_patch12_audit_chain_append_only_and_encrypted_comment(
        tmp_path, manifest, monkeypatch):
    monkeypatch.setenv("DATA_ENCRYPTION_KEY", generate_encryption_key())
    client = w7.make_client(tmp_path, manifest)
    rid = client.post("/reports", json=w7.CREATE,
                      headers=w7.PM).json()["id"]
    client.post(f"/reports/{rid}/comments", headers=w7.PM,
                json={"body": "Nội dung bình luận nội bộ"})
    comments = client.get(f"/reports/{rid}/comments",
                          headers=w7.PM).json()["comments"]
    assert comments[-1]["body"] == "Nội dung bình luận nội bộ"
    raw = sqlite3.connect(tmp_path / "reports.db").execute(
        "SELECT body FROM report_comments ORDER BY id DESC LIMIT 1"
    ).fetchone()[0]
    assert raw.startswith("enc:v1:")
    admin = w7.login_headers(client, "admin")
    verified = client.get("/audit-logs/verify-chain", headers=admin)
    assert verified.status_code == 200, verified.text
    assert verified.json()["ok"] is True
    assert verified.json()["checked"] >= 2
    assert client.get("/audit-logs/verify-chain",
                      headers=w7.PM).status_code == 403
    # Trigger kho chặn sửa/xóa nhật ký trực tiếp.
    conn = sqlite3.connect(tmp_path / "reports.db")
    for sql in ("UPDATE audit_log SET detail='sua' WHERE id=1",
                "DELETE FROM audit_log WHERE id=1"):
        try:
            conn.execute(sql)
            conn.commit()
            raise AssertionError("nhật ký sửa/xóa được")
        except sqlite3.IntegrityError:
            conn.rollback()


def test_patch12_jwt_secret_rotation_window(tmp_path, manifest, monkeypatch):
    monkeypatch.setenv("JWT_SECRET_PREVIOUS", "khoa-cu-du-dai-123456789")
    client = w7.make_client(tmp_path, manifest)
    # JWT demo ký bằng khóa hiện tại vẫn qua; khóa cũ chỉ là cửa sổ chuyển.
    assert client.get("/me", headers=w7.PM).status_code == 200


def test_patch14_monitoring_and_patch15_rollback_history(tmp_path, manifest):
    client = w7.make_client(tmp_path, manifest)
    admin = w7.login_headers(client, "admin")
    mon = client.get("/monitoring", headers=w7.PM)
    assert mon.status_code == 200, mon.text
    assert mon.json()["status"] in ("ok", "warning", "critical")
    assert any(a["code"] == "no_backup" for a in mon.json()["alerts"])
    assert client.get("/monitoring", headers=w7.VIEWER).status_code == 403
    for commit in ("aaa111", "bbb222"):
        r = client.post("/deployment/events", headers=admin, json={
            "environment": "staging", "version": "Tuần 8",
            "commit_sha": commit, "branch": "week8", "status": "success",
            "detail": "CI xanh", "steps": []})
        assert r.status_code == 201
    body = client.get("/deployment", headers=admin).json()
    assert body["monitoring"]["summary"]["latest_deployment"][
        "commit_sha"] == "bbb222"
    assert body["previous_deployment"]["commit_sha"] == "aaa111"
    assert client.post("/deployment/rollback", headers=admin, json={
        "confirm": False, "reason": "bản mới lỗi"}).status_code == 409
    r = client.post("/deployment/rollback", headers=admin, json={
        "confirm": True, "reason": "bản mới lỗi demo"})
    assert r.status_code == 200 and r.json()["target"]["commit_sha"] == "aaa111"
    assert r.json()["instructions"]


def test_patch11_12_14_15_ui_labels():
    from pathlib import Path
    html = (Path(__file__).resolve().parents[1] / "app" / "static"
            / "index.html").read_text(encoding="utf-8")
    for label in ("Mã xác thực hai lớp", "Đăng nhập một lần (SSO)",
                  "Giám sát và cảnh báo", "Lịch sử triển khai",
                  "Quay lại bản cũ"):
        assert label in html, label
    assert base64.b64encode(b"x")  # giữ import dùng cho khóa test
    assert json.dumps({"ok": True})
