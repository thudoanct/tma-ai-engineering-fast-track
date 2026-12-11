"""Đo phân bố điểm similarity trên 30 case gold — căn cứ chọn ngưỡng.

Chạy từ thư mục w4-starter (db phải Up, .env có key):
    python scripts\\measure_scores.py

Việc này trả lời câu hỏi "ngưỡng đặt bao nhiêu thì có căn cứ": với
mỗi case gold, gọi /search (top_k=5) và ghi lại điểm của chunk hạng
nhất (top-1). Sau đó in riêng cho từng nhóm:
- answerable:   top-1 THẤP nhất  -> ngưỡng phải nằm DƯỚI số này,
  nếu không sẽ chặn nhầm câu trả lời được.
- unanswerable: top-1 CAO nhất   -> ngưỡng nên nằm TRÊN số này để
  câu không-có-đáp-án bị chặn ngay từ retrieval.
Nếu khoảng giữa hai số đó tồn tại, bất kỳ ngưỡng nào trong khoảng
đều tách sạch hai nhóm trên bộ gold. Ngưỡng mặc định trong code là
0.30 (rag.DEFAULT_MIN_SCORE, chỉnh bằng RAG_MIN_SCORE trong .env).

Chỉ tốn 30 lượt embedding (qua /search), KHÔNG gọi chat model.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

KIT_ROOT = Path(__file__).resolve().parents[2]
GOLD_PATH = KIT_ROOT / "data" / "evaluation" / "rag_gold.json"
DEFAULT_MIN_SCORE = 0.30


def main() -> None:
    gold = json.loads(GOLD_PATH.read_text(encoding="utf-8"))
    client = TestClient(app)
    top1_by_type: dict[str, list[tuple[str, float]]] = {}
    for case in gold:
        resp = client.post("/search", json={
            "question": case["question"],
            "project_id": case["project_id"],
            "top_k": 5,
        })
        resp.raise_for_status()
        results = resp.json()["chunks"]
        top1 = results[0]["score"] if results else 0.0
        top1_by_type.setdefault(case["type"], []).append(
            (case["question_id"], round(top1, 3)))

    for ctype, rows in sorted(top1_by_type.items()):
        scores = [s for _, s in rows]
        print(f"{ctype}: n={len(rows)}  min={min(scores)}  max={max(scores)}")

    ans = [s for _, s in top1_by_type.get("answerable", [])]
    una = [s for _, s in top1_by_type.get("unanswerable", [])]
    if ans and una:
        lo, hi = max(una), min(ans)
        print()
        print(f"Khoảng tách sạch: ({lo}, {hi})"
              f"  — ngưỡng mặc định {DEFAULT_MIN_SCORE} "
              f"{'NẰM TRONG khoảng' if lo < DEFAULT_MIN_SCORE < hi else 'NẰM NGOÀI khoảng — cân nhắc chỉnh RAG_MIN_SCORE'}")
        worst_ans = min(top1_by_type["answerable"], key=lambda t: t[1])
        worst_una = max(top1_by_type["unanswerable"], key=lambda t: t[1])
        print(f"Answerable sát ngưỡng nhất: {worst_ans[0]} top-1 = {worst_ans[1]}")
        print(f"Unanswerable sát ngưỡng nhất: {worst_una[0]} top-1 = {worst_una[1]}")


if __name__ == "__main__":
    main()
