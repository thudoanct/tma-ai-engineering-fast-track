"""Test ba tool + lớp kiểm quyền, bằng mock Jira giả."""

from datetime import date

from app.services.jira_client import JiraAccessDenied
from app.services.tools import execute_tool

TODAY = date(2026, 11, 20)
SPRINT_ISSUES = [
    {"issue_key": "ALPHA-102", "project_id": "ALPHA", "sprint_id": 12,
     "status": "In Progress", "summary": "s", "assignee": "Binh",
     "due_date": "2026-11-17", "blocker": None,
     "issue_type": "Task", "priority": "P2"},
]


class FakeJira:
    def __init__(self):
        self.calls = []

    def get_project_info(self, project_key, allowed_project):
        self.calls.append(("get_project_info", project_key))
        return {"project_key": project_key, "issue_count": 10}

    def get_sprint_issues(self, project_key, sprint_id, allowed_project):
        self.calls.append(("get_sprint_issues", project_key, sprint_id))
        return SPRINT_ISSUES

    def get_issue_details(self, issue_key, allowed_project):
        self.calls.append(("get_issue_details", issue_key))
        return dict(SPRINT_ISSUES[0])


def run(tool, args, allowed="ALPHA", jira=None):
    return execute_tool(
        tool, args, allowed_project=allowed, today=TODAY, jira=jira or FakeJira()
    )


def test_get_project_info_ok():
    result, entry = run("get_project_info", {"project_key": "ALPHA"})
    assert result["issue_count"] == 10
    assert entry.status == "ok"


def test_get_sprint_issues_includes_python_analysis():
    result, entry = run(
        "get_sprint_issues", {"project_key": "ALPHA", "sprint_id": 12}
    )
    assert entry.status == "ok"
    assert entry.issue_keys == ["ALPHA-102"]
    assert result["analysis"]["overdue"][0]["issue_key"] == "ALPHA-102"


def test_get_issue_details_ok():
    result, entry = run("get_issue_details", {"issue_key": "ALPHA-102"})
    assert result["issue_key"] == "ALPHA-102"
    assert entry.status == "ok"


def test_cross_project_blocked_before_jira_call():
    jira = FakeJira()
    result, entry = run(
        "get_sprint_issues",
        {"project_key": "BETA", "sprint_id": 12},
        allowed="ALPHA",
        jira=jira,
    )
    assert entry.status == "blocked"
    assert result["error"] == "access_denied"
    assert jira.calls == []  # chặn trước khi chạm mock Jira


def test_cross_project_issue_key_blocked():
    result, entry = run(
        "get_issue_details", {"issue_key": "GAMMA-103"}, allowed="ALPHA"
    )
    assert entry.status == "blocked"
    assert result["error"] == "access_denied"


def test_invalid_args_rejected():
    result, entry = run("get_issue_details", {"issue_key": "XYZ-1"})
    assert entry.status == "error"
    assert result["error"] == "invalid_args"


def test_unknown_tool_rejected():
    result, entry = run("delete_issue", {"issue_key": "ALPHA-102"})
    assert entry.status == "error"
    assert result["error"] == "unknown_tool"


def test_mock_jira_403_becomes_blocked():
    class DenyingJira(FakeJira):
        def get_project_info(self, project_key, allowed_project):
            raise JiraAccessDenied("/projects/ALPHA")

    result, entry = run(
        "get_project_info", {"project_key": "ALPHA"}, jira=DenyingJira()
    )
    assert entry.status == "blocked"
    assert result["error"] == "access_denied"
