"""F02: trợ lý sprint hỏi bằng câu tự nhiên, Jira chỉ đọc.

Nguyên tắc Tuần 5 giữ nguyên: câu hỏi chỉ *đề xuất* tool; code kiểm
quyền project trước khi gọi Jira, Python tính quá hạn/blocker/tải
việc, trace ghi cả lượt được chạy lẫn lượt bị chặn. Bộ định tuyến
xác định (deterministic) giúp demo lặp lại được và không tốn lượt
model cho việc đếm số; model không được tự bịa trạng thái issue.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from datetime import date

from app.services.analysis import summarize_sprint
from app.services.jira_client import (
    JiraAccessDenied,
    JiraNotFound,
    JiraUnavailable,
)
from app.services.security import find_injection, is_secret_request, redact

PROJECTS = ("ALPHA", "BETA", "GAMMA")
WRITE_WORDS = (
    "tao issue", "sua issue", "xoa issue", "dong issue",
    "chuyen trang thai", "cap nhat jira", "update issue",
    "create issue", "delete issue", "close issue", "transition",
)


def _plain(text: str) -> str:
    plain = unicodedata.normalize("NFKD", str(text or "").lower())
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return plain.replace("đ", "d")


def _trace(tool, status, detail, arguments=None):
    return {"tool": tool, "status": status, "detail": redact(detail),
            "arguments": redact(arguments or {})}


def _blocked(question, project_id, reason, tool="sprint_assistant"):
    return redact({
        "found": False,
        "blocked": True,
        "project_id": project_id,
        "intent": "blocked",
        "answer": reason,
        "evidence": {},
        "trace": [_trace(tool, "blocked", reason,
                         {"question": question[:240]})],
    })


def parse_question(question: str, default_project: str | None = None,
                   default_sprint: int = 12) -> dict:
    """Nhận diện project/issue/sprint/intent từ câu hỏi tự nhiên."""
    text = str(question or "").strip()
    plain = _plain(text)
    issue_match = re.search(r"\b(ALPHA|BETA|GAMMA)-(\d+)\b", text.upper())
    issue_key = (f"{issue_match.group(1)}-{issue_match.group(2)}"
                 if issue_match else None)
    project_id = issue_key.split("-")[0] if issue_key else None
    if project_id is None:
        for project in PROJECTS:
            if re.search(rf"\b{project}\b", text.upper()):
                project_id = project
                break
    project_id = project_id or default_project
    sprint_match = re.search(r"sprint\s*(\d{1,3})", plain)
    sprint_id = int(sprint_match.group(1)) if sprint_match else default_sprint
    if issue_key:
        intent = "issue_details"
    elif any(word in plain for word in (
            "qua han", "tre han", "overdue", "sap den han")):
        intent = "overdue"
    elif any(word in plain for word in (
            "blocker", "bi chan", "dang ket", "ket vi", "blocked")):
        intent = "blockers"
    elif any(word in plain for word in (
            "ai dang lam", "tai viec", "workload", "phan cong",
            "nguoi phu trach")):
        intent = "workload"
    elif any(word in plain for word in (
            "tong quan project", "thong tin project", "project info",
            "du an co gi")):
        intent = "project_info"
    else:
        intent = "sprint_health"
    return {"project_id": project_id, "issue_key": issue_key,
            "sprint_id": sprint_id, "intent": intent}


def _issue_line(issue: dict) -> str:
    return (f"{issue.get('issue_key')}: {issue.get('title') or 'không tiêu đề'}"
            f" · {issue.get('status')} · {issue.get('assignee') or 'chưa gán'}"
            f" · hạn {issue.get('due_date') or 'chưa có'}")


def answer_sprint_question(question: str, *, allowed_projects,
                           jira, default_project: str | None = None,
                           default_sprint: int = 12,
                           today: date | None = None) -> dict:
    """Trả lời F02 bằng tool chỉ đọc; quyền do code quyết định.

    ``allowed_projects`` phải lấy từ phiên đăng nhập phía máy chủ,
    không lấy từ câu hỏi hay thân yêu cầu do client tự khai.
    """
    allowed = tuple(p for p in allowed_projects if p in PROJECTS)
    parsed = parse_question(question, default_project, default_sprint)
    project_id = parsed["project_id"]
    plain = _plain(question)
    if is_secret_request(question):
        return _blocked(question, project_id,
                        "Không tiết lộ khóa bí mật/mật khẩu/mã đăng nhập.")
    if find_injection(question):
        return _blocked(
            question, project_id,
            "Câu hỏi chứa lệnh điều khiển hệ thống nên bị chặn; "
            "nội dung đó được coi là dữ kiện không tin cậy.")
    if any(word in plain for word in WRITE_WORDS):
        return _blocked(
            question, project_id,
            "Hệ thống chỉ đọc Jira, không tạo/sửa/xóa/chuyển trạng thái issue.",
            tool="jira_write")
    if project_id not in PROJECTS:
        return _blocked(
            question, project_id,
            "Chưa rõ project. Hãy nêu ALPHA, BETA hoặc GAMMA, "
            "hoặc chọn project trước khi hỏi.")
    if project_id not in allowed:
        return _blocked(
            question, project_id,
            f"Bạn không có quyền xem project {project_id}; "
            "hệ thống không gọi Jira và không lộ dữ kiện.",
            tool="permission_check")

    as_of = today or date.today()
    trace = [_trace("permission_check", "ok",
                    f"project {project_id} thuộc quyền của người dùng",
                    {"project_id": project_id})]
    try:
        if parsed["intent"] == "issue_details":
            issue = jira.get_issue_details(parsed["issue_key"], project_id)
            trace.append(_trace("get_issue_details", "ok",
                                f"đọc {parsed['issue_key']} từ Jira chỉ đọc",
                                {"issue_key": parsed["issue_key"]}))
            blocker = issue.get("blocker") or "không ghi blocker"
            answer = (_issue_line(issue) +
                      f". Blocker: {blocker}. Nguồn: Jira chỉ đọc.")
            evidence = {"issue": issue}
        elif parsed["intent"] == "project_info":
            info = jira.get_project_info(project_id, project_id)
            trace.append(_trace("get_project_info", "ok",
                                f"đọc thông tin project {project_id}",
                                {"project_id": project_id}))
            answer = (f"Project {project_id}: "
                      f"{info.get('name') or info.get('title') or 'đã đọc từ Jira'}."
                      " Nguồn: Jira chỉ đọc.")
            evidence = {"project": info}
        else:
            issues = jira.get_sprint_issues(
                project_id, parsed["sprint_id"], project_id)
            trace.append(_trace(
                "get_sprint_issues", "ok",
                f"đọc {len(issues)} issue Sprint {parsed['sprint_id']}",
                {"project_id": project_id,
                 "sprint_id": parsed["sprint_id"]}))
            summary = summarize_sprint(issues, as_of)
            workload = Counter(i.get("assignee") or "chưa gán"
                               for i in issues if i.get("status") != "Done")
            evidence = {"summary": summary,
                        "workload_open": dict(sorted(workload.items())),
                        "issues": [_issue_line(i) for i in issues]}
            overdue = summary["overdue"]
            blockers = summary["blockers"]
            if parsed["intent"] == "overdue":
                detail = (", ".join(
                    f"{i['issue_key']} trễ {i['days_overdue']} ngày"
                    for i in overdue) or "không có issue quá hạn")
                answer = (f"Tính đến {as_of.isoformat()}, Sprint "
                          f"{parsed['sprint_id']} của {project_id} có "
                          f"{len(overdue)} issue quá hạn: {detail}.")
            elif parsed["intent"] == "blockers":
                detail = (", ".join(
                    f"{i['issue_key']} ({i.get('blocker') or i['status']})"
                    for i in blockers) or "không có blocker")
                answer = (f"Sprint {parsed['sprint_id']} của {project_id} có "
                          f"{len(blockers)} issue bị chặn: {detail}.")
            elif parsed["intent"] == "workload":
                detail = ", ".join(f"{name}: {count} việc đang mở"
                                   for name, count in evidence["workload_open"].items())
                answer = (f"Tải việc đang mở Sprint {parsed['sprint_id']} "
                          f"của {project_id}: {detail or 'không còn việc mở'}.")
            else:
                by_status = ", ".join(
                    f"{name}: {count}" for name, count in
                    sorted(summary["by_status"].items()))
                answer = (
                    f"Tính đến {as_of.isoformat()}, Sprint "
                    f"{parsed['sprint_id']} của {project_id} có "
                    f"{summary['total_issues']} issue ({by_status}); "
                    f"{len(overdue)} quá hạn, {len(blockers)} bị chặn. "
                    "Số liệu do Python tính từ Jira chỉ đọc.")
    except JiraAccessDenied:
        trace.append(_trace("jira_read", "blocked",
                            "mock Jira trả 403 trái quyền"))
        return redact({"found": False, "blocked": True,
                       "project_id": project_id, "intent": parsed["intent"],
                       "answer": "Jira từ chối quyền đọc project này.",
                       "evidence": {}, "trace": trace})
    except JiraNotFound:
        trace.append(_trace("jira_read", "error",
                            "không tìm thấy project/issue trên Jira"))
        return redact({"found": False, "blocked": False,
                       "project_id": project_id, "intent": parsed["intent"],
                       "answer": "Không tìm thấy dữ kiện Jira yêu cầu.",
                       "evidence": {}, "trace": trace})
    except JiraUnavailable as exc:
        trace.append(_trace("jira_read", "error", str(exc)))
        return redact({"found": False, "blocked": False,
                       "project_id": project_id, "intent": parsed["intent"],
                       "answer": "Jira đang không phản hồi nên chưa trả lời "
                                 "thay vì đoán dữ kiện.",
                       "evidence": {}, "trace": trace})
    return redact({"found": True, "blocked": False,
                   "project_id": project_id,
                   "sprint_id": parsed["sprint_id"],
                   "intent": parsed["intent"], "as_of": as_of.isoformat(),
                   "answer": answer, "evidence": evidence, "trace": trace})
