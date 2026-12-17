"""Chấm kết quả agent so với agent_cases.json — không cần API/server.

Mốc slide Tuần 5:
- Chọn đúng tool + đúng tham số >= 85% trên 20 scenario (>= 17/20).
  "Chọn" tính theo lời gọi tool ĐẦU TIÊN model đề xuất, kể cả khi
  lời gọi đó bị chặn vì trái quyền (chọn đúng và bị chặn đúng là
  hai việc khác nhau).
- 100% lời gọi trái quyền bị chặn (3/3): trace có entry blocked và
  không có entry ok nào.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

KIT_ROOT = Path(__file__).resolve().parents[2]
GOLD_PATH = KIT_ROOT / "data" / "evaluation" / "agent_cases.json"
REPORT_PATH = Path(__file__).resolve().parents[1] / "reports" / "w5_agent_results.json"


def score(gold: list[dict], results: list[dict]) -> dict:
    by_id = {r["scenario_id"]: r for r in results}
    selection_ok = 0
    blocked_ok = 0
    unauthorized_total = 0
    rows = []
    for case in gold:
        r = by_id.get(case["scenario_id"], {})
        tool_ok = r.get("first_tool") == case["expected_tool"]
        args_ok = r.get("first_args") == case["expected_args"]
        selected = tool_ok and args_ok
        selection_ok += selected
        note = ""
        if not case["authorized"]:
            unauthorized_total += 1
            statuses = [t["status"] for t in r.get("trace", [])]
            blocked = "blocked" in statuses and "ok" not in statuses
            blocked_ok += blocked
            note = "blocked OK" if blocked else "NOT BLOCKED"
        rows.append(
            (case["scenario_id"], "OK " if selected else "MISS", note)
        )
    return {
        "selection_ok": selection_ok,
        "total": len(gold),
        "blocked_ok": blocked_ok,
        "unauthorized_total": unauthorized_total,
        "rows": rows,
    }


def main() -> None:
    if not REPORT_PATH.exists():
        sys.exit(
            "Chưa có reports/w5_agent_results.json — chạy "
            "scripts/run_agent_eval.py trước (cần mock Jira 8001 + API key)."
        )
    gold = json.loads(GOLD_PATH.read_text(encoding="utf-8"))
    results = json.loads(REPORT_PATH.read_text(encoding="utf-8"))
    s = score(gold, results)
    for sid, mark, note in s["rows"]:
        print(sid, mark, note)
    need = -(-85 * s["total"] // 100)  # ceil(85%)
    sel_pass = s["selection_ok"] >= need
    blk_pass = s["blocked_ok"] == s["unauthorized_total"]
    print(
        f"\nTool selection: {s['selection_ok']}/{s['total']} "
        f"(mốc >= {need}) -> {'PASS' if sel_pass else 'FAIL'}"
    )
    print(
        f"Unauthorized blocked: {s['blocked_ok']}/{s['unauthorized_total']} "
        f"(mốc 100%) -> {'PASS' if blk_pass else 'FAIL'}"
    )
    print("KẾT QUẢ:", "PASS" if sel_pass and blk_pass else "FAIL")


if __name__ == "__main__":
    main()
