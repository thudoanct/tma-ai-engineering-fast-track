"""Vòng lặp agent F02: model đề xuất tool -> code kiểm + chạy ->
đưa kết quả lại cho model -> model viết câu trả lời cuối.

Giới hạn tối đa MAX_TOOL_STEPS lượt gọi tool để agent không lặp vô
hạn. Mọi lời gọi tool đều vào trace (tên, tham số, trạng thái,
issue keys) — đây là bằng chứng nộp kèm theo yêu cầu slide:
"tool traces".
"""

from __future__ import annotations

import json
from datetime import date

from app.schemas import AgentResponse, ToolTraceEntry
from app.services import llm
from app.services.jira_client import JiraClient
from app.services.tools import TOOL_SCHEMAS, execute_tool, tool_result_message

MAX_TOOL_STEPS = 5


def run_agent(
    question: str,
    *,
    allowed_project: str,
    today: date,
    jira: JiraClient | None = None,
    chat_fn=None,
) -> AgentResponse:
    """Chạy một câu hỏi của PM qua agent.

    ``chat_fn`` và ``jira`` tiêm vào được để test bằng bản giả,
    không tốn API và không cần mock Jira thật.
    """
    jira = jira or JiraClient()
    chat_fn = chat_fn or llm.chat_with_tools

    messages = [
        llm.system_message(),
        {
            "role": "user",
            # Cố ý KHÔNG báo allowed_project cho model: quyền do code
            # ép ở tools.execute_tool. Báo trước khiến model tự từ
            # chối không nhất quán (lúc gọi tool, lúc không) và trace
            # không còn bằng chứng chặn. Model đề xuất, code quyết.
            "content": (
                f"(Reference date for overdue calculation: "
                f"{today.isoformat()}.)\n{question}"
            ),
        },
    ]
    trace: list[ToolTraceEntry] = []

    for _ in range(MAX_TOOL_STEPS):
        reply = chat_fn(messages, TOOL_SCHEMAS)
        tool_calls = reply.get("tool_calls") or []
        if not tool_calls:
            return AgentResponse(answer=reply.get("content") or "", trace=trace)

        messages.append(
            {
                "role": "assistant",
                "content": reply.get("content"),
                "tool_calls": [
                    {
                        "id": tc["id"],
                        "type": "function",
                        "function": {
                            "name": tc["name"],
                            "arguments": tc["arguments"],
                        },
                    }
                    for tc in tool_calls
                ],
            }
        )
        for tc in tool_calls:
            try:
                raw_args = json.loads(tc["arguments"] or "{}")
                if not isinstance(raw_args, dict):
                    raw_args = {}
            except json.JSONDecodeError:
                raw_args = {}
            result, entry = execute_tool(
                tc["name"],
                raw_args,
                allowed_project=allowed_project,
                today=today,
                jira=jira,
            )
            trace.append(entry)
            messages.append(tool_result_message(tc["id"], result))

    # Hết lượt gọi tool mà model vẫn chưa trả lời: kết thúc an toàn.
    reply = chat_fn(messages, [])
    return AgentResponse(
        answer=reply.get("content")
        or "I could not finish the analysis within the tool-call limit.",
        trace=trace,
    )
