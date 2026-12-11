"""Chạy đo retrieval trên 20 query gold (tốn embedding API).

Gọi endpoint /search qua TestClient — đúng đường ống thật — với
top_k=10 (để lúc chấm còn biết đoạn đúng nằm ở hạng 6-10 hay mất
hẳn), ghi reports/w3_retrieval_results.json. Chấm bằng
scripts/evaluate_retrieval.py (không tốn API).
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

# Gốc kit là 2 nấc lên trên (scripts -> w3-starter -> gốc kit):
# 1 nấc chỉ tới w3-starter, nơi không có thư mục data/.
KIT_ROOT = Path(__file__).resolve().parents[2]
GOLD_PATH = KIT_ROOT / "data" / "evaluation" / "retrieval_gold.json"
# reports/ nằm trong w3-starter nên đường này vẫn là 1 nấc.
OUT_PATH = Path(__file__).resolve().parents[1] / "reports" / "w3_retrieval_results.json"


def main() -> None:
    gold = json.loads(GOLD_PATH.read_text(encoding="utf-8"))
    client = TestClient(app)
    results = []
    for q in gold:
        resp = client.post("/search", json={
            "question": q["question"],
            "project_id": q["project_id"],
            "top_k": 10,
        })
        if resp.status_code != 200:
            print(f"{q['query_id']}: HTTP {resp.status_code} — {resp.text[:200]}")
            results.append({**q, "chunks": [], "error": resp.status_code})
            continue
        body = resp.json()
        results.append({**q, "chunks": body["chunks"]})
        print(f"{q['query_id']}: {len(body['chunks'])} chunk(s)")
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(results, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    print(f"Wrote {len(results)} results to {OUT_PATH}")


if __name__ == "__main__":
    main()
