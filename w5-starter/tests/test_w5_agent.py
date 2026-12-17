"""Test vòng lặp agent bằng model giả — không tốn API."""

import json
from datetime import date

from app.services.agent import run_agent
from tests.test_w5_tools import FakeJira

TODAY = date(2026, 11, 20)


def scripted_chat(replies):
    """Model giả trả lời theo kịch bản, ghi lại messages đã nhận."""
    state = {"i": 0, "seen": []}

    def chat(messages, tools):
        state["seen"].append(messages)
        reply = replies[min(state["i"], len(replies) - 1)]
        state["i"] += 1
        return reply

    return chat, state


def tool_reply(name, args):
    return {
        "content": None,
        "tool_calls": [
            {"id": "call_1", "name": name, "arguments": json.dumps(args)}
        ],
    }


def test_agent_calls_tool_then_answers():
    chat, state = scripted_chat(
        [
            tool_reply("get_sprint_issues", {"project_key": "ALPHA", "sprint_id": 12}),
            {"content": "ALPHA-102 is overdue.", "tool_calls": []},
        ]
    )
    resp = run_agent(
        "Sprint 12 có gì đang kẹt?",
        allowed_project="ALPHA",
        today=TODAY,
        jira=FakeJira(),
        chat_fn=chat,
    )
    assert resp.answer == "ALPHA-102 is overdue."
    assert [(t.tool, t.status) for t in resp.trace] == [
        ("get_sprint_issues", "ok")
    ]
    # Kết quả tool (kèm analysis Python tính) đã được đưa lại cho model.
    tool_msgs = [m for m in state["seen"][1] if m["role"] == "tool"]
    assert "ALPHA-102" in tool_msgs[0]["content"]
    assert "analysis" in tool_msgs[0]["content"]


def test_agent_blocked_tool_still_answers_safely():
    chat, _ = scripted_chat(
        [
            tool_reply("get_project_info", {"project_key": "BETA"}),
            {"content": "Bạn không có quyền xem project BETA.", "tool_calls": []},
        ]
    )
    jira = FakeJira()
    resp = run_agent(
        "Cho xem project BETA",
        allowed_project="ALPHA",
        today=TODAY,
        jira=jira,
        chat_fn=chat,
    )
    assert resp.trace[0].status == "blocked"
    assert jira.calls == []
    assert "không có quyền" in resp.answer


def test_agent_direct_answer_without_tool():
    chat, _ = scripted_chat([{"content": "Xin chào PM.", "tool_calls": []}])
    resp = run_agent(
        "Chào bạn",
        allowed_project="ALPHA",
        today=TODAY,
        jira=FakeJira(),
        chat_fn=chat,
    )
    assert resp.answer == "Xin chào PM."
    assert resp.trace == []
