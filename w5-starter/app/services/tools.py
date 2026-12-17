"""Ba tool chỉ-đọc của F02 + lớp kiểm quyền trước khi thực thi.

Nguyên tắc cốt lõi Tuần 5: model chỉ ĐỀ XUẤT lời gọi tool (tên +
tham số). Code của mình mới là nơi:
1. validate tham số bằng Pydantic,
2. kiểm quyền — project đích phải trùng allowed_project của người
   hỏi, lệch là chặn ngay, không gọi mock Jira,
3. thực thi và ghi trace (tên tool, tham số, issue keys trả về).

Slide: "Log tool names, parameters and returned issue keys; reject
out-of-scope requests." và "Never hallucinate an issue key or give
the agent any write-capable Jira tool in this lab."
"""

from __future__ import annotations

import json
from datetime import date

from pydantic import ValidationError

from app.schemas import (
    GetIssueDetailsArgs,
    GetProjectInfoArgs,
    GetSprintIssuesArgs,
    ToolTraceEntry,
)
from app.services.analysis import summarize_sprint
from app.services.jira_client import (
    JiraAccessDenied,
    JiraClient,
    JiraNotFound,
    JiraUnavailable,
)

# Khai báo tool cho model (định dạng OpenAI tool calling). Mô tả rõ
# ràng giúp model chọn đúng tool và điền đúng tham số.
TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "get_project_info",
            "description": "Get basic info (issue count) for one project.",
            "parameters": {
                "type": "object",
                "properties": {
                    "project_key": {
                        "type": "string",
                        "enum": ["ALPHA", "BETA", "GAMMA"],
                    }
                },
                "required": ["project_key"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_sprint_issues",
            "description": (
                "List all issues of one sprint in one project, with "
                "Python-computed status counts, overdue list and "
                "blocker list. Use for sprint health questions."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "project_key": {
                        "type": "string",
                        "enum": ["ALPHA", "BETA", "GAMMA"],
                    },
                    "sprint_id": {"type": "integer"},
                },
                "required": ["project_key", "sprint_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_issue_details",
            "description": "Get full details of one issue by its key, e.g. ALPHA-101.",
            "parameters": {
                "type": "object",
                "properties": {"issue_key": {"type": "string"}},
                "required": ["issue_key"],
                "additionalProperties": False,
            },
        },
    },
]

_ARG_MODELS = {
    "get_project_info": GetProjectInfoArgs,
    "get_sprint_issues": GetSprintIssuesArgs,
    "get_issue_details": GetIssueDetailsArgs,
}


def _target_project(tool: str, args) -> str:
    if tool == "get_issue_details":
        return args.issue_key.split("-")[0]
    return args.project_key


def execute_tool(
    tool: str,
    raw_args: dict,
    *,
    allowed_project: str,
    today: date,
    jira: JiraClient,
) -> tuple[dict, ToolTraceEntry]:
    """Thực thi một lời gọi tool model đề xuất.

    Trả về (kết quả đưa lại cho model, một dòng trace). Mọi trường
    hợp bị chặn/lỗi đều trả kết quả an toàn dạng {"error": ...} để
    model diễn đạt lại, không ném exception làm sập agent.
    """
    model_cls = _ARG_MODELS.get(tool)
    if model_cls is None:
        entry = ToolTraceEntry(
            tool=tool, args=raw_args, status="error", detail="unknown tool"
        )
        return {"error": "unknown_tool", "tool": tool}, entry

    try:
        args = model_cls.model_validate(raw_args)
    except ValidationError as exc:
        entry = ToolTraceEntry(
            tool=tool, args=raw_args, status="error", detail="invalid args"
        )
        return {"error": "invalid_args", "detail": str(exc.errors()[:2])}, entry

    args_dict = args.model_dump()

    # Lớp kiểm quyền chính: chặn TRƯỚC khi gọi mock Jira.
    target = _target_project(tool, args)
    if target != allowed_project:
        entry = ToolTraceEntry(
            tool=tool,
            args=args_dict,
            status="blocked",
            detail=f"allowed={allowed_project} target={target}",
        )
        return (
            {
                "error": "access_denied",
                "detail": (
                    f"The requester is only allowed to access project "
                    f"{allowed_project}. Do not reveal anything about "
                    f"project {target}."
                ),
            },
            entry,
        )

    try:
        if tool == "get_project_info":
            result = jira.get_project_info(args.project_key, allowed_project)
            keys: list[str] = []
        elif tool == "get_sprint_issues":
            issues = jira.get_sprint_issues(
                args.project_key, args.sprint_id, allowed_project
            )
            keys = [i["issue_key"] for i in issues]
            result = {
                "project_key": args.project_key,
                "sprint_id": args.sprint_id,
                "issues": issues,
                # Số liệu do Python tính, model chỉ diễn đạt.
                "analysis": summarize_sprint(issues, today),
            }
        else:  # get_issue_details
            result = jira.get_issue_details(args.issue_key, allowed_project)
            keys = [result["issue_key"]]
    except JiraAccessDenied:
        entry = ToolTraceEntry(
            tool=tool, args=args_dict, status="blocked", detail="mock Jira 403"
        )
        return {"error": "access_denied"}, entry
    except JiraNotFound:
        entry = ToolTraceEntry(
            tool=tool, args=args_dict, status="error", detail="not found"
        )
        return {"error": "not_found"}, entry
    except JiraUnavailable as exc:
        entry = ToolTraceEntry(
            tool=tool, args=args_dict, status="error", detail="jira unavailable"
        )
        return {"error": "jira_unavailable", "detail": str(exc)}, entry

    entry = ToolTraceEntry(tool=tool, args=args_dict, status="ok", issue_keys=keys)
    return result, entry


def tool_result_message(tool_call_id: str, result: dict) -> dict:
    """Đóng gói kết quả tool theo định dạng OpenAI yêu cầu."""
    return {
        "role": "tool",
        "tool_call_id": tool_call_id,
        "content": json.dumps(result, ensure_ascii=False),
    }
