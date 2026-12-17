"""Test tính overdue/blocker bằng Python — ngày tham chiếu truyền vào."""

from datetime import date

from app.services.analysis import find_blockers, find_overdue, summarize_sprint

ISSUES = [
    {"issue_key": "ALPHA-101", "status": "Done", "assignee": "Anh",
     "due_date": "2026-11-17", "blocker": None},
    {"issue_key": "ALPHA-102", "status": "In Progress", "assignee": "Binh",
     "due_date": "2026-11-17", "blocker": None},
    {"issue_key": "ALPHA-103", "status": "Blocked", "assignee": "Chi",
     "due_date": "2026-11-17", "blocker": "Awaiting API contract"},
    {"issue_key": "ALPHA-104", "status": "To Do", "assignee": "Dung",
     "due_date": "2026-12-02", "blocker": None},
]


def test_overdue_excludes_done_and_not_yet_due():
    overdue = find_overdue(ISSUES, date(2026, 11, 20))
    assert [o["issue_key"] for o in overdue] == ["ALPHA-102", "ALPHA-103"]
    assert overdue[0]["days_overdue"] == 3


def test_overdue_depends_on_reference_date():
    # Cùng dữ kiện, ngày tham chiếu sớm hơn thì chưa ai quá hạn —
    # đây là lý do hàm nhận ngày truyền vào thay vì tự lấy hôm nay.
    assert find_overdue(ISSUES, date(2026, 11, 16)) == []


def test_blockers():
    blockers = find_blockers(ISSUES)
    assert [b["issue_key"] for b in blockers] == ["ALPHA-103"]
    assert blockers[0]["blocker"] == "Awaiting API contract"


def test_summarize_sprint():
    s = summarize_sprint(ISSUES, date(2026, 11, 20))
    assert s["as_of"] == "2026-11-20"
    assert s["total_issues"] == 4
    assert s["by_status"]["Done"] == 1
    assert len(s["overdue"]) == 2
    assert len(s["blockers"]) == 1
