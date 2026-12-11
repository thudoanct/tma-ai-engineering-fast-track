"""Chạy đo RAG trên 30 case gold (tốn embedding + chat API).

Gọi endpoint /ask qua TestClient — đúng đường ống thật — với top_k=5,
ghi reports/w4_rag_results.json. Chấm bằng scripts/evaluate_rag.py
(không tốn API).

Điều kiện trước: DB pgvector đã nạp 15 tài liệu từ Tuần 3 (không cần
nạp lại nếu DB còn nguyên; nếu DB bị xóa thì chạy lại
python scripts\\ingest.py trong w3-starter trước), .env có
OPENAI_API_KEY + OPENAI_MODEL (chat) + OPENAI_EMBEDDING_MODEL.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

# Gốc kit là 2 nấc lên trên (scripts -> w4-starter -> gốc kit):
# 1 nấc chỉ tới w4-starter, nơi không có thư mục data/.
KIT_ROOT = Path(__file__).resolve().parents[2]
GOLD_PATH = KIT_ROOT / "data" / "evaluation" / "rag_gold.json"
# reports/ nằm trong w4-starter nên đường này vẫn là 1 nấc.
OUT_PATH = Path(__file__).resolve().parents[1] / "reports" / "w4_rag_results.json"


def main() -> None:
    gold = json.loads(GOLD_PATH.read_text(encoding="utf-8"))
    client = TestClient(app)
    results = []
    for q in gold:
        resp = client.post("/ask", json={
            "question": q["question"],
            "project_id": q["project_id"],
            "top_k": 5,
        })
        if resp.status_code != 200:
            print(f"{q['question_id']}: HTTP {resp.status_code} — {resp.text[:200]}")
            results.append({**q, "answer": "", "found": False,
                            "citations": [], "error": resp.status_code})
            continue
        body = resp.json()
        results.append({**q, "answer": body["answer"], "found": body["found"],
                        "citations": body["citations"]})
        print(f"{q['question_id']}: found={body['found']} "
              f"citations={[c['document_id'] for c in body['citations']]}")
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(results, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    print(f"Wrote {len(results)} results to {OUT_PATH}")


if __name__ == "__main__":
    main()
