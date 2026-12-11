"""Chấm Recall@5 từ file kết quả của run_retrieval.py (không tốn API).

Luật chấm (theo slide 26): một query ĐẠT khi document_id của đoạn
chứa đáp án (relevant_doc_ids trong gold) xuất hiện trong top-5
chunk trả về. Recall@5 = số query đạt / 20; mốc đạt >= 80% (>= 16/20).
- Rò rỉ: chunk nào trong top-5 có project_id khác query -> đếm riêng,
  mốc cứng là 0.
- Miss được tách 2 nhóm để biết sửa chỗ nào: đoạn đúng ở hạng 6-10
  (vấn đề ranking/chunking) và không có trong top-10 (vấn đề ingest).
"""

import json
import sys
from pathlib import Path

RESULTS_PATH = Path(__file__).resolve().parents[1] / "reports" / "w3_retrieval_results.json"


def score(results: list[dict]) -> dict:
    total = len(results)
    hits = 0
    leaks = 0
    rank_6_10 = 0
    not_found = 0
    per_query = []
    for r in results:
        chunks = r.get("chunks", [])
        top5_docs = [c["document_id"] for c in chunks[:5]]
        leaks += sum(1 for c in chunks[:5] if c["project_id"] != r["project_id"])
        wanted = set(r["relevant_doc_ids"])
        rank = next((i + 1 for i, c in enumerate(chunks)
                     if c["document_id"] in wanted), None)
        hit = rank is not None and rank <= 5
        hits += 1 if hit else 0
        if not hit:
            if rank is not None:
                rank_6_10 += 1
            else:
                not_found += 1
        per_query.append({"query_id": r["query_id"], "hit": hit, "rank": rank})
    return {
        "total": total,
        "hits": hits,
        "recall_at_5": hits / total if total else 0.0,
        "pass": total == 20 and hits >= 16 and leaks == 0,
        "leaks": leaks,
        "miss_rank_6_10": rank_6_10,
        "miss_not_found": not_found,
        "per_query": per_query,
    }


def main() -> None:
    results = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    s = score(results)
    for q in s["per_query"]:
        print(f"{q['query_id']}: {'HIT' if q['hit'] else 'MISS'}"
              f" (rank={q['rank']})")
    print(f"Recall@5: {s['hits']}/{s['total']} = {s['recall_at_5']:.1%} "
          f"(mốc >= 80%)")
    print(f"Rò rỉ project khác trong top-5: {s['leaks']} (mốc = 0)")
    print(f"Miss ở hạng 6-10: {s['miss_rank_6_10']}; "
          f"không thấy trong top-10: {s['miss_not_found']}")
    print("PASS" if s["pass"] else "CHƯA ĐẠT")


if __name__ == "__main__":
    main()
