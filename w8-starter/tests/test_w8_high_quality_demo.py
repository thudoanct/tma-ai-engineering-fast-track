"""Bản demo chất lượng cao: F02, quality, readiness, hardening cơ bản."""
import os

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.main import create_app
from app.schemas import DeploymentEventRequest
from app.services.auth import load_users
from tests.test_w8_sprint_assistant import FakeJira


def client(tmp_path, monkeypatch=None):
    if monkeypatch is not None:
        monkeypatch.setenv("RATE_LIMIT_SPRINT_ASK_PER_MINUTE", "2")
    app = create_app(db_path=str(tmp_path / "reports.db"), jira=FakeJira())
    return TestClient(app)


def login(c, username="pm-alpha", password="Demo@Alpha1"):
    response = c.post("/auth/login",
                      json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_sprint_ask_api_trace_and_cross_project_block(tmp_path):
    c = client(tmp_path)
    headers = login(c)
    ok = c.post("/sprint/ask", headers=headers, json={
        "project_id": "ALPHA", "sprint_id": 12, "today": "2026-11-20",
        "question": "Sprint 12 của ALPHA đang ổn không?"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["found"] is True
    assert ok.json()["trace"][-1]["tool"] == "get_sprint_issues"
    blocked = c.post("/sprint/ask", headers=headers, json={
        "question": "BETA-105 đang ở trạng thái nào?"})
    assert blocked.status_code == 200
    assert blocked.json()["blocked"] is True
    assert "không có quyền" in blocked.json()["answer"]


def test_quality_and_ready_are_pm_admin_only(tmp_path):
    c = client(tmp_path)
    pm = login(c)
    quality = c.get("/quality", headers=pm)
    assert quality.status_code == 200, quality.text
    assert quality.json()["evaluations"]["security"]["label"] == "10/10"
    assert quality.json()["scope"] == "project thuộc quyền của bạn"
    ready = c.get("/ready", headers=pm)
    assert ready.status_code == 200
    assert ready.json()["readiness"]["api"] == "ok"
    viewer = login(c, "viewer-alpha", "Demo@Viewer1")
    assert c.get("/quality", headers=viewer).status_code == 403
    assert c.get("/ready", headers=viewer).status_code == 403


def test_security_headers_and_rate_limit(tmp_path, monkeypatch):
    c = client(tmp_path, monkeypatch)
    health = c.get("/health")
    assert health.headers["x-content-type-options"] == "nosniff"
    assert health.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in health.headers[
        "content-security-policy"]
    headers = login(c)
    payload = {"project_id": "ALPHA",
               "question": "Sprint 12 của ALPHA đang ổn không?"}
    assert c.post("/sprint/ask", headers=headers,
                  json=payload).status_code == 200
    assert c.post("/sprint/ask", headers=headers,
                  json=payload).status_code == 200
    limited = c.post("/sprint/ask", headers=headers, json=payload)
    assert limited.status_code == 429
    assert limited.headers["retry-after"]


def test_log_url_rejects_javascript_and_allows_github():
    with pytest.raises(ValidationError):
        DeploymentEventRequest(log_url="javascript:alert(1)")
    ok = DeploymentEventRequest(
        log_url="https://github.com/thudoanct/repo/actions/runs/1",
        steps=[{"key": "test", "status": "success",
                "log_url": "https://github.com/thudoanct/repo/actions"}])
    assert ok.log_url.startswith("https://github.com/")


def test_railway_environment_fails_closed_without_real_users(monkeypatch):
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("AUTH_USERS_JSON", raising=False)
    monkeypatch.setenv("RAILWAY_PROJECT_ID", "project-demo")
    with pytest.raises(RuntimeError, match="không dùng tài khoản demo"):
        load_users()


def test_pm_monitoring_scope_excludes_other_project_events(tmp_path):
    app = create_app(db_path=str(tmp_path / "reports.db"), jira=FakeJira())
    store = app.state.store
    store.record_system_event(
        "alpha_event", "ALPHA ok", level="error", component="test",
        actor="pm-alpha", project_id="ALPHA")
    store.record_system_event(
        "beta_event", "BETA secret detail", level="error",
        component="test", actor="pm-beta", project_id="BETA")
    c = TestClient(app)
    headers = login(c)
    events = c.get("/system-events", headers=headers)
    assert events.status_code == 200
    text = events.text
    assert "alpha_event" in text
    assert "beta_event" not in text
    assert os.environ.get("APP_ENV") != "production"
