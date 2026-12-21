"""Unit test bản giả: không cần OpenAI, không cần mock Jira thật."""
import json
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services.jira_client import JiraUnavailable
from app.services.workflow import ReportStore, create_report

TODAY = date(2026, 11, 20)


def fake_issues(project):
    return [
        {"issue_key": f"{project}-102", "status": "In Progress", "assignee": "An",
         "due_date": "2026-11-17", "blocker": None},
        {"issue_key": f"{project}-103", "status": "Blocked", "assignee": "Chi",
         "due_date": "2026-11-17", "blocker": "Awaiting API contract"},
        {"issue_key": f"{project}-104", "status": "Done", "assignee": "An",
         "due_date": "2026-11-17", "blocker": None},
    ]


class FakeJira:
    def get_sprint_issues(self, project_key, sprint_id, allowed_project):
        assert project_key == allowed_project
        return fake_issues(project_key)


class DownJira:
    def get_sprint_issues(self, *a):
        raise JiraUnavailable("connection refused")


@pytest.fixture()
def manifest(tmp_path):
    docs = tmp_path / "data" / "documents"
    docs.mkdir(parents=True)
    (docs / "REQ-01.md").write_text("UAT sign-off 2026-11-20. Risk: identity service.", encoding="utf-8")
    (docs / "REQ-02.md").write_text("Beta UAT 2026-11-27.", encoding="utf-8")
    m = docs / "manifest.json"
    m.write_text(json.dumps([
        {"doc_id": "REQ-01", "project_id": "ALPHA", "title": "Alpha scope",
         "path": "data/documents/REQ-01.md", "uat": "2026-11-20", "risk": "identity"},
        {"doc_id": "REQ-02", "project_id": "BETA", "title": "Beta",
         "path": "data/documents/REQ-02.md", "uat": "2026-11-27", "risk": "webhook"},
    ]), encoding="utf-8")
    return m


def make_client(tmp_path, manifest, jira=None, llm_fn=None):
    app = create_app(db_path=tmp_path / "reports.db", jira=jira or FakeJira(),
                     llm_fn=llm_fn or (lambda ev: "LLM draft"), manifest_path=manifest)
    return TestClient(app)


def create_alpha(client):
    r = client.post("/reports", json={"project_id": "ALPHA", "allowed_project": "ALPHA",
                                      "today": "2026-11-20"})
    assert r.status_code == 201, r.text
    return r.json()


def test_create_draft_awaiting_review_with_sources(tmp_path, manifest):
    body = create_alpha(make_client(tmp_path, manifest))
    assert body["status"] == "awaiting_review"
    assert body["check_url"].endswith(body["id"])
    sections = body["draft"]["sections"]
    assert set(sections) == {"progress", "blockers", "risks", "actions", "missing"}
    assert "ALPHA-103" in sections["blockers"]
    assert "REQ-01" in sections["risks"] and "REQ-02" not in str(body["draft"])
    steps = [t["step"] for t in body["trace"]]
    assert steps[:4] == ["permission_check", "gather_jira", "gather_docs", "draft_report"]


def test_unauthorized_project_blocked_no_leak(tmp_path, manifest):
    client = make_client(tmp_path, manifest)
    r = client.post("/reports", json={"project_id": "BETA", "allowed_project": "ALPHA",
                                      "today": "2026-11-20"})
    assert r.status_code == 403
    assert "BETA-103" not in r.text and "REQ-02" not in r.text


def test_send_before_approve_409_and_audit(tmp_path, manifest):
    client = make_client(tmp_path, manifest)
    rid = create_alpha(client)["id"]
    r = client.post(f"/reports/{rid}/send")
    assert r.status_code == 409
    got = client.get(f"/reports/{rid}").json()
    assert got["status"] == "awaiting_review"
    assert any(a["action"] == "send_blocked" for a in got["audit"])


def test_approve_then_send_once(tmp_path, manifest):
    client = make_client(tmp_path, manifest)
    rid = create_alpha(client)["id"]
    r = client.post(f"/reports/{rid}/approve", json={"reviewer": "pm-alpha"})
    assert r.status_code == 200 and r.json()["status"] == "approved"
    assert client.post(f"/reports/{rid}/approve", json={"reviewer": "pm-alpha"}).status_code == 409
    r = client.post(f"/reports/{rid}/send")
    assert r.status_code == 200 and r.json()["status"] == "sent"
    assert any(a["action"] == "sent" for a in r.json()["audit"])
    assert client.post(f"/reports/{rid}/send").status_code == 409


def test_reject_then_send_blocked(tmp_path, manifest):
    client = make_client(tmp_path, manifest)
    rid = create_alpha(client)["id"]
    r = client.post(f"/reports/{rid}/reject", json={"reviewer": "pm-alpha", "reason": "thiếu số"})
    assert r.json()["status"] == "rejected"
    assert client.post(f"/reports/{rid}/send").status_code == 409


def test_jira_down_partial_failure(tmp_path, manifest):
    body = create_alpha(make_client(tmp_path, manifest, jira=DownJira()))
    assert body["status"] == "awaiting_review"
    assert "jira_unavailable" in body["draft"]["sections"]["missing"]
    assert "ALPHA-103" not in body["draft"]["text"]
    assert any(t["step"] == "gather_jira" and t["status"] == "error" for t in body["trace"])


def test_docs_missing_partial_failure(tmp_path):
    client = make_client(tmp_path, tmp_path / "nope" / "manifest.json")
    body = create_alpha(client)
    assert "Thiếu bằng chứng tài liệu" in body["draft"]["sections"]["missing"]
    assert "ALPHA-103" in body["draft"]["sections"]["blockers"]


def test_llm_failure_falls_back_to_template(tmp_path, manifest):
    def boom(ev):
        raise RuntimeError("OpenAI down")
    body = create_alpha(make_client(tmp_path, manifest, llm_fn=boom))
    assert body["status"] == "awaiting_review"
    assert "template Python" in body["draft"]["sections"]["missing"]
    assert "ALPHA-103" in body["draft"]["text"]


def test_workflow_direct_unauthorized_raises(tmp_path, manifest):
    store = ReportStore(tmp_path / "r.db")
    with pytest.raises(PermissionError):
        create_report(store, project_id="BETA", allowed_project="ALPHA", today=TODAY,
                      jira=FakeJira(), llm_fn=lambda ev: "x", manifest_path=manifest)
