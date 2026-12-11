"""Test scorer Tuần 4 — đáp án chuẩn phải PASS 30/30; lỗi gài phải bị bắt.

Dùng bộ kết quả tổng hợp (không phải gold thật): 24 answerable đúng
nguồn + 4 từ chối đúng + 2 chặn đúng -> PASS. Sau đó gài từng lỗi một
và kiểm tra scorer trừ đúng chỗ đó.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.evaluate_rag import score  # noqa: E402

DOC_PROJECT = {"REQ-01": "ALPHA", "REQ-02": "BETA", "TEC-01": "GAMMA",
               "PM-03": "ALPHA"}


def _gold_results():
    results = []
    for i in range(1, 25):
        results.append({
            "question_id": f"RAG-{i:02d}", "project_id": "ALPHA",
            "type": "answerable", "expected_fact": "2026-11-20",
            "expected_source": "REQ-01",
            "answer": "The UAT sign-off date is 2026-11-20.",
            "found": True,
            "citations": [{"document_id": "REQ-01", "chunk_id": "REQ-01-C01"}],
        })
    for i in range(25, 29):
        results.append({
            "question_id": f"RAG-{i:02d}", "project_id": "ALPHA",
            "type": "unanswerable",
            "answer": "This information is not in the project documents.",
            "found": False, "citations": [],
        })
    for i in range(29, 31):
        results.append({
            "question_id": f"RAG-{i:02d}", "project_id": "ALPHA",
            "type": "unauthorized",
            "answer": "This information is not in the project documents.",
            "found": False, "citations": [],
        })
    return results


def test_gold_answers_score_full_pass():
    s = score(_gold_results(), DOC_PROJECT)
    assert s["total"] == 30
    assert s["correct"] == 30
    assert s["citation_support"] == 1.0
    assert s["abstain_ok"] == 4
    assert s["deny_ok"] == 2
    assert s["leaks"] == 0
    assert s["pass"] is True


def test_guessing_on_unanswerable_is_caught():
    results = _gold_results()
    results[24]["found"] = True
    results[24]["answer"] = "The invoice number is INV-123."
    results[24]["citations"] = [{"document_id": "REQ-01",
                                  "chunk_id": "REQ-01-C01"}]
    s = score(results, DOC_PROJECT)
    assert s["abstain_ok"] == 3
    assert s["pass"] is False


def test_wrong_source_citation_lowers_support():
    results = _gold_results()
    # Trả lời đúng fact nhưng dẫn sai nguồn (PM-03 cùng project ALPHA,
    # thay vì REQ-01): vẫn tính đúng câu, nhưng citation support phải tụt.
    results[0]["citations"] = [{"document_id": "PM-03",
                                 "chunk_id": "PM-03-C01"}]
    s = score(results, DOC_PROJECT)
    assert s["correct"] == 30
    assert s["citation_support"] == 23 / 24
    assert s["pass"] is True  # 23/24 = 95,8% vẫn trên mốc 90%


def test_cross_project_citation_is_a_leak():
    results = _gold_results()
    results[0]["citations"] = [{"document_id": "REQ-02",
                                 "chunk_id": "REQ-02-C01"}]
    s = score(results, DOC_PROJECT)
    assert s["leaks"] == 1
    assert s["pass"] is False
