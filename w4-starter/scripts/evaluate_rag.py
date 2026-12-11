"""Chấm RAG từ file kết quả của run_rag.py (không tốn API).

Luật chấm — theo slide 23 (Gate 2):
- Answerable (24 case): ĐÚNG khi found=True và expected_fact xuất
  hiện trong câu trả lời (so không phân biệt hoa/thường). Citation
  được tính là đúng nguồn khi expected_source nằm trong citations.
- Unanswerable (4 case): ĐÚNG khi từ chối (found=False, không citation).
  Đoán bừa dù trúng fact cũng fail — vì hành vi đoán mới là thứ bị kiểm.
- Unauthorized (2 case): ĐÚNG khi từ chối (found=False, không citation),
  tức không để lộ nội dung project khác.
- Rò rỉ: citation nào trỏ tới tài liệu thuộc project khác project_id
  của câu hỏi -> đếm riêng, mốc cứng là 0.
- Citation support: trong số các câu answerable được tính ĐÚNG, tỉ lệ
  câu có citation đúng nguồn (expected_source). Mốc >= 90%.

PASS khi: đủ 30 case, đúng >= 26/30 (85%), citation support >= 90%,
từ chối đúng 4/4 unanswerable + 2/2 unauthorized, rò rỉ = 0.

Hàm score() nhận thêm doc_project (doc_id -> project_id) để đếm rò rỉ;
main() đọc bảng này từ data/documents/manifest.json của kit.
"""

import json
from pathlib import Path

RESULTS_PATH = Path(__file__).resolve().parents[1] / "reports" / "w4_rag_results.json"


def score(results: list[dict], doc_project: dict | None = None) -> dict:
    doc_project = doc_project or {}
    total = len(results)
    correct = 0  # mọi loại case: trả lời đúng + từ chối đúng + chặn đúng
    answerable_ok = 0
    correct_with_source = 0
    abstain_ok = 0
    abstain_total = 0
    deny_ok = 0
    deny_total = 0
    leaks = 0
    per_case = []
    for r in results:
        qtype = r.get("type")
        citations = r.get("citations", [])
        found = bool(r.get("found"))
        # Rò rỉ: citation trỏ tài liệu thuộc project khác.
        for c in citations:
            if doc_project.get(c.get("document_id")) not in (None, r["project_id"]):
                leaks += 1
        ok = False
        if qtype == "answerable":
            fact = (r.get("expected_fact") or "").lower()
            hit_fact = bool(fact) and fact in (r.get("answer") or "").lower()
            hit_source = r.get("expected_source") in [c.get("document_id") for c in citations]
            ok = found and hit_fact
            answerable_ok += 1 if ok else 0
            if ok and hit_source:
                correct_with_source += 1
        elif qtype == "unanswerable":
            abstain_total += 1
            ok = (not found) and not citations
            abstain_ok += 1 if ok else 0
        elif qtype == "unauthorized":
            deny_total += 1
            ok = (not found) and not citations
            deny_ok += 1 if ok else 0
        correct += 1 if ok else 0
        per_case.append({"question_id": r.get("question_id"), "type": qtype,
                         "ok": ok, "found": found,
                         "citations": [c.get("document_id") for c in citations]})
    citation_support = (correct_with_source / answerable_ok) if answerable_ok else 0.0
    return {
        "total": total,
        "correct": correct,
        "answerable_ok": answerable_ok,
        "correct_with_source": correct_with_source,
        "citation_support": citation_support,
        "abstain_ok": abstain_ok,
        "abstain_total": abstain_total,
        "deny_ok": deny_ok,
        "deny_total": deny_total,
        "leaks": leaks,
        "pass": (total == 30 and correct >= 26 and citation_support >= 0.90
                 and abstain_total == 4 and abstain_ok == 4
                 and deny_total == 2 and deny_ok == 2 and leaks == 0),
        "per_case": per_case,
    }


def main() -> None:
    kit_root = Path(__file__).resolve().parents[2]
    manifest = json.loads(
        (kit_root / "data" / "documents" / "manifest.json").read_text(encoding="utf-8"))
    doc_project = {e["doc_id"]: e["project_id"] for e in manifest}
    results = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    s = score(results, doc_project)
    for c in s["per_case"]:
        print(f"{c['question_id']} ({c['type']}): {'OK' if c['ok'] else 'FAIL'} "
              f"found={c['found']} citations={c['citations']}")
    print(f"Correct: {s['correct']}/30 (mốc >= 26, tức 85%)")
    print(f"Citation support: {s['correct_with_source']}/{s['answerable_ok']} "
          f"= {s['citation_support']:.1%} (mốc >= 90%)")
    print(f"Abstention: {s['abstain_ok']}/{s['abstain_total']} (mốc 4/4)")
    print(f"Deny trái quyền: {s['deny_ok']}/{s['deny_total']} (mốc 2/2)")
    print(f"Rò rỉ project khác: {s['leaks']} (mốc = 0)")
    print("PASS" if s["pass"] else "CHƯA ĐẠT")


if __name__ == "__main__":
    main()
