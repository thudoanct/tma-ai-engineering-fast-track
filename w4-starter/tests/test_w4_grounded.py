"""Test luồng RAG Tuần 4 — dùng FakeStore + hàm nhúng giả + LLM giả,
không cần Postgres/API thật.

Kiểm chứng 3 quy tắc cứng của rag.py (prompt không thay thế được code):
1. Có evidence + citation đúng -> trả lời kèm citation thật.
2. Citation lạ (không nằm trong evidence) bị bỏ; found=True mà không
   còn citation hợp lệ -> ép thành không tìm thấy.
3. Không có chunk nào -> từ chối ngay, KHÔNG gọi LLM.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.schemas import Citation, GroundedAnswer, NOT_FOUND_TEXT  # noqa: E402
from app.services.rag import ask_question  # noqa: E402
from app.services.store import FakeStore  # noqa: E402

CHUNKS = [
    {"chunk_id": "REQ-01-C01", "document_id": "REQ-01", "project_id": "ALPHA",
     "text": "UAT sign-off date: 2026-11-20.", "start_char": 0, "end_char": 10},
    {"chunk_id": "PM-03-C01", "document_id": "PM-03", "project_id": "ALPHA",
     "text": "UAT sign-off date: 2026-11-20.", "start_char": 0, "end_char": 10},
    {"chunk_id": "REQ-02-C01", "document_id": "REQ-02", "project_id": "BETA",
     "text": "UAT sign-off date: 2026-11-27.", "start_char": 0, "end_char": 10},
]


def _fake_embed(texts):
    return [[1.0, 0.0, 0.5] for _ in texts]


def _store():
    return FakeStore(CHUNKS, _fake_embed([c["text"] for c in CHUNKS]))


def _good_llm(question, chunks):
    return GroundedAnswer(
        answer="The UAT sign-off date is 2026-11-20.",
        found=True,
        citations=[Citation(document_id="REQ-01", chunk_id="REQ-01-C01",
                            passage="UAT sign-off date: 2026-11-20.")],
    )


def test_answerable_returns_real_citation():
    r = ask_question("What is the UAT sign-off date?", "ALPHA", _store(),
                     embed_fn=_fake_embed, answer_fn=_good_llm)
    assert r["found"] is True
    assert "2026-11-20" in r["answer"]
    assert r["citations"][0]["document_id"] == "REQ-01"
    # Passage trả về là nguyên văn evidence, không phải bản model chép.
    assert r["citations"][0]["passage"] == "UAT sign-off date: 2026-11-20."
    # Không citation nào của BETA lọt vào.
    assert all(c["document_id"] != "REQ-02" for c in r["citations"])


def test_strange_citation_is_dropped_and_forces_abstain():
    def bad_llm(question, chunks):
        return GroundedAnswer(
            answer="The UAT sign-off date is 2026-11-27.",
            found=True,
            citations=[Citation(document_id="REQ-02", chunk_id="REQ-02-C01",
                                passage="UAT sign-off date: 2026-11-27.")],
        )

    # REQ-02 là BETA: không nằm trong evidence của câu hỏi ALPHA nên
    # citation này phải bị bỏ, và đáp án bị ép thành không tìm thấy.
    r = ask_question("What is the UAT sign-off date?", "ALPHA", _store(),
                     embed_fn=_fake_embed, answer_fn=bad_llm)
    assert r["found"] is False
    assert r["answer"] == NOT_FOUND_TEXT
    assert r["citations"] == []


def test_found_without_citation_forces_abstain():
    def bare_llm(question, chunks):
        return GroundedAnswer(answer="The date is 2026-11-20.",
                              found=True, citations=[])

    r = ask_question("What is the UAT sign-off date?", "ALPHA", _store(),
                     embed_fn=_fake_embed, answer_fn=bare_llm)
    assert r["found"] is False
    assert r["answer"] == NOT_FOUND_TEXT


def test_no_chunks_abstains_without_calling_llm():
    called = []

    def spy_llm(question, chunks):
        called.append(question)
        return _good_llm(question, chunks)

    empty = FakeStore([], [])
    r = ask_question("What is the invoice number?", "ALPHA", empty,
                     embed_fn=_fake_embed, answer_fn=spy_llm)
    assert called == []  # không gọi LLM khi không có evidence
    assert r["found"] is False
    assert r["answer"] == NOT_FOUND_TEXT
    assert r["citations"] == []


def test_unanswerable_llm_abstain_passes_through():
    def abstain_llm(question, chunks):
        return GroundedAnswer(answer=NOT_FOUND_TEXT, found=False, citations=[])

    r = ask_question("What is the final project invoice number?", "ALPHA",
                     _store(), embed_fn=_fake_embed, answer_fn=abstain_llm)
    assert r["found"] is False
    assert r["citations"] == []
