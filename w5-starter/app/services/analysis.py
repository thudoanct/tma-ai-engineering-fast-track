"""Tính toán sprint bằng Python thuần — deterministic, không dùng LLM.

Slide Tuần 5: "Compute overdue/blocker flags in Python; ask LLM to
summarize only the evidence." Đếm số và so ngày là việc code làm
chính xác tuyệt đối; model chỉ diễn đạt kết quả đã tính.

Ngày tham chiếu được TRUYỀN VÀO (tham số ``today``), hàm không tự
gọi date.today() bên trong — nhờ vậy test ghim được ngày cố định và
kết quả lặp lại được, demo luôn nêu rõ "tính đến ngày ...".
Dữ kiện kit: due_date muộn nhất là 2026-12-02 nên nếu lấy ngày thật
khi chạy thì mọi issue chưa Done đều quá hạn.
"""

from __future__ import annotations

from collections import Counter
from datetime import date


def find_overdue(issues: list[dict], today: date) -> list[dict]:
    """Issue chưa Done và due_date đã qua so với ``today``."""
    overdue = []
    for issue in issues:
        if issue["status"] == "Done":
            continue
        due = date.fromisoformat(issue["due_date"])
        if due < today:
            overdue.append(
                {
                    "issue_key": issue["issue_key"],
                    "status": issue["status"],
                    "assignee": issue["assignee"],
                    "due_date": issue["due_date"],
                    "days_overdue": (today - due).days,
                }
            )
    return sorted(overdue, key=lambda x: x["issue_key"])


def find_blockers(issues: list[dict]) -> list[dict]:
    """Issue đang Blocked hoặc có ghi blocker."""
    blockers = []
    for issue in issues:
        if issue["status"] == "Blocked" or issue.get("blocker"):
            blockers.append(
                {
                    "issue_key": issue["issue_key"],
                    "status": issue["status"],
                    "assignee": issue["assignee"],
                    "blocker": issue.get("blocker"),
                }
            )
    return sorted(blockers, key=lambda x: x["issue_key"])


def summarize_sprint(issues: list[dict], today: date) -> dict:
    """Bằng chứng đã tính sẵn để model diễn đạt, không tự đếm."""
    return {
        "as_of": today.isoformat(),
        "total_issues": len(issues),
        "by_status": dict(Counter(i["status"] for i in issues)),
        "overdue": find_overdue(issues, today),
        "blockers": find_blockers(issues),
    }
