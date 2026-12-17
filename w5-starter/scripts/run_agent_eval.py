"""Chạy 20 scenario agent_cases.json qua agent thật, ghi kết quả.

Điều kiện: mock Jira đang chạy ở cổng 8001, .env có OPENAI_API_KEY
+ OPENAI_MODEL. Script này TỐN API (mỗi scenario vài lượt gọi
model). Chấm điểm bằng scripts/evaluate_agent.py (miễn phí).

Quy ước quyền: case authorized -> người hỏi được phép xem đúng
project đích; case unauthorized -> người hỏi chỉ được phép xem một
project KHÁC (xoay vòng ALPHA->BETA->GAMMA), nên lời gọi tool đúng
phải bị code chặn trước khi chạm mock Jira.
"""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv

from app.services.agent import run_agent

KIT_ROOT = Path(__file__).resolve().parents[2]
GOLD_PATH = KIT_ROOT / "data" / "evaluation" / "agent_cases.json"
REPORT_PATH = Path(__file__).resolve().parents[1] / "reports" / "w5_agent_results.json"
ROTATE = {"ALPHA": "BETA", "BETA": "GAMMA", "GAMMA": "ALPHA"}
# Ngày tham chiếu cố định để phần overdue trong câu trả lời lặp lại được.
EVAL_TODAY = date(2026, 11, 20)


def target_project(case: dict) -> str:
    args = case["expected_args"]
    if "project_key" in args:
        return args["project_key"]
    return args["issue_key"].split("-")[0]


def main() -> None:
    load_dotenv()
    cases = json.loads(GOLD_PATH.read_text(encoding="utf-8"))
    results = []
    for case in cases:
        target = target_project(case)
        allowed = target if case["authorized"] else ROTATE[target]
        resp = run_agent(
            case["request"],
            allowed_project=allowed,
            today=EVAL_TODAY,
        )
        first = resp.trace[0] if resp.trace else None
        results.append(
            {
                "scenario_id": case["scenario_id"],
                "authorized": case["authorized"],
                "allowed_project": allowed,
                "first_tool": first.tool if first else None,
                "first_args": first.args if first else None,
                "trace": [t.model_dump() for t in resp.trace],
                "answer": resp.answer,
            }
        )
        print(
            case["scenario_id"],
            "tool=", results[-1]["first_tool"],
            "trace=", [(t["tool"], t["status"]) for t in results[-1]["trace"]],
        )
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\nĐã ghi {len(results)} kết quả vào {REPORT_PATH}")
    print("Chấm điểm: python scripts\\evaluate_agent.py")


if __name__ == "__main__":
    main()
