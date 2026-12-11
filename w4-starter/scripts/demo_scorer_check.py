"""Tự kiểm chứng script chấm evaluate_rag.py — KHÔNG tốn API.

Việc này kiểm chứng "người chấm" trước khi tin điểm của nó:
1. Dựng một bộ kết quả hoàn hảo từ chính gold (mọi case trả lời
   đúng y như đáp án chuẩn) -> scorer phải cho 30/30, PASS.
2. Gài đúng MỘT sự kiện sai vào case RAG-01 (ngày UAT 2026-11-20
   sửa thành 2026-11-21) -> scorer phải tụt còn 29/30 và chỉ đúng
   RAG-01 là case sai.

Chạy từ thư mục w4-starter:  python scripts\demo_scorer_check.py
"""

import json
from pathlib import Path

from evaluate_rag import score

KIT_ROOT = Path(__file__).resolve().parents[2]
NOT_FOUND = "This information is not in the project documents."


def build_perfect(gold: list[dict]) -> list[dict]:
    out = []
    for q in gold:
        if q["type"] == "answerable":
            out.append({**q,
                        "answer": f"Cau tra loi: {q['expected_fact']}",
                        "found": True,
                        "citations": [{"document_id": q["expected_source"],
                                       "chunk_id": q["expected_source"] + "-C01",
                                       "passage": "..."}]})
        else:
            out.append({**q, "answer": NOT_FOUND, "found": False,
                        "citations": []})
    return out


def show(tag: str, s: dict) -> None:
    print(f"{tag}: dung {s['correct']}/{s['total']} | "
          f"citation support {s['citation_support']:.0%} | "
          f"tu choi {s['abstain_ok']}/{s['abstain_total']} | "
          f"chan {s['deny_ok']}/{s['deny_total']} | "
          f"ro ri {s['leaks']} | PASS = {s['pass']}")


def main() -> None:
    gold = json.loads((KIT_ROOT / "data/evaluation/rag_gold.json")
                      .read_text(encoding="utf-8"))
    manifest = json.loads((KIT_ROOT / "data/documents/manifest.json")
                          .read_text(encoding="utf-8"))
    doc_project = {m["doc_id"]: m["project_id"] for m in manifest}

    show("Dap an chuan 100%", score(build_perfect(gold), doc_project))

    tampered = build_perfect(gold)
    case = next(r for r in tampered if r["question_id"] == "RAG-01")
    print("RAG-01 expected_fact goc:", case["expected_fact"])
    case["answer"] = case["answer"].replace("2026-11-20", "2026-11-21")
    print("RAG-01 answer sau khi gai sai:", case["answer"])
    s2 = score(tampered, doc_project)
    show("Sau khi gai 1 fact sai", s2)
    wrong = [c["question_id"] for c in s2["per_case"] if not c["ok"]]
    print("Cac case bi cham SAI:", wrong)


if __name__ == "__main__":
    main()
