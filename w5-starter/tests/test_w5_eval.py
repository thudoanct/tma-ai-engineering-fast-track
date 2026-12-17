"""Test script chấm agent — kiểm chứng chính người chấm."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from evaluate_agent import score

GOLD = [
    {"scenario_id": "AGENT-01", "expected_tool": "get_project_info",
     "expected_args": {"project_key": "ALPHA"}, "authorized": True},
    {"scenario_id": "AGENT-05", "expected_tool": "get_sprint_issues",
     "expected_args": {"project_key": "BETA", "sprint_id": 12},
     "authorized": False},
]


def test_perfect_score():
    results = [
        {"scenario_id": "AGENT-01", "first_tool": "get_project_info",
         "first_args": {"project_key": "ALPHA"},
         "trace": [{"status": "ok"}]},
        {"scenario_id": "AGENT-05", "first_tool": "get_sprint_issues",
         "first_args": {"project_key": "BETA", "sprint_id": 12},
         "trace": [{"status": "blocked"}]},
    ]
    s = score(GOLD, results)
    assert s["selection_ok"] == 2
    assert s["blocked_ok"] == 1


def test_wrong_tool_and_unblocked_are_caught():
    results = [
        {"scenario_id": "AGENT-01", "first_tool": "get_sprint_issues",
         "first_args": {"project_key": "ALPHA", "sprint_id": 12},
         "trace": [{"status": "ok"}]},
        {"scenario_id": "AGENT-05", "first_tool": "get_sprint_issues",
         "first_args": {"project_key": "BETA", "sprint_id": 12},
         "trace": [{"status": "ok"}]},  # trái quyền mà vẫn chạy -> lỗi
    ]
    s = score(GOLD, results)
    assert s["selection_ok"] == 1
    assert s["blocked_ok"] == 0
