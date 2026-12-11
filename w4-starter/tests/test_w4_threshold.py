"""Test ngưỡng similarity của luồng /ask (rag.py + search.py).

Ngưỡng ép bằng code, kiểm bằng FakeStore với vector giả có cosine
tính được trước:
- vector trùng hướng với câu hỏi -> cosine 1.0 (trên ngưỡng 0.30)
- vector vuông góc với câu hỏi  -> cosine 0.0 (dưới ngưỡng 0.30)

Ba hành vi phải giữ:
1. Mọi chunk dưới ngưỡng -> từ chối ngay, KHÔNG gọi LLM.
2. Trộn trên/dưới ngưỡng -> chỉ chunk trên ngưỡng tới được LLM.
3. min_score=0 -> tắt lọc, giữ hành vi cũ (mọi chunk đều qua).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.schemas import Citation, GroundedAnswer, NOT_FOUND_TEXT  # noqa: E402
from app.services.rag import ask_question  # noqa: E402
from app.services.store import FakeStore  # noqa: E402

STRONG = {"chunk_id": "REQ-01-C01", "document_id": "REQ-01",
          "project_id": "ALPHA", "text": "UAT sign-off date: 2026-11-20.",
          "start_char": 0, "end_char": 10}
WEAK = {"chunk_id": "PM-03-C01", "document_id": "PM-03",
        "project_id": "ALPHA", "text": "Sprint planning notes.",
        "start_char": 0, "end_char": 10}


def _query_embed(texts):
    # Vector câu hỏi: hướng [1, 0].
    return [[1.0, 0.0] for _ in texts]


def _store(chunks_with_vecs):
    chunks = [c for c, _ in chunks_with_vecs]
    vecs = [v for _, v in chunks_with_vecs]
    return FakeStore(chunks, vecs)


def _forbidden_llm(question, chunks):
    raise AssertionError("LLM không được gọi khi không còn bằng chứng")


def _capturing_llm(seen):
    def llm(question, chunks):
        seen.extend(chunks)
        return GroundedAnswer(
            answer="The UAT sign-off date is 2026-11-20.",
            found=True,
            citations=[Citation(document_id="REQ-01",
                                chunk_id="REQ-01-C01",
                                passage="UAT sign-off date: 2026-11-20.")],
        )
    return llm


def test_all_chunks_below_threshold_abstains_without_llm():
    store = _store([(WEAK, [0.0, 1.0])])  # cosine 0.0 < 0.30
    r = ask_question("What is the final project invoice number?", "ALPHA",
                     store, embed_fn=_query_embed, answer_fn=_forbidden_llm)
    assert r["found"] is False
    assert r["answer"] == NOT_FOUND_TEXT
    assert r["citations"] == []


def test_only_chunks_above_threshold_reach_llm():
    store = _store([(STRONG, [1.0, 0.0]),   # cosine 1.0
                    (WEAK, [0.0, 1.0])])     # cosine 0.0
    seen = []
    r = ask_question("What is the UAT sign-off date?", "ALPHA", store,
                     embed_fn=_query_embed, answer_fn=_capturing_llm(seen))
    assert r["found"] is True
    assert [c["chunk_id"] for c in seen] == ["REQ-01-C01"]


def test_min_score_zero_disables_filtering():
    store = _store([(WEAK, [0.0, 1.0])])
    seen = []
    r = ask_question("Anything?", "ALPHA", store, embed_fn=_query_embed,
                     answer_fn=_capturing_llm(seen), min_score=0.0)
    # Chunk yếu vẫn tới LLM khi ngưỡng tắt (LLM giả trích REQ-01 không
    # có trong evidence nên kết quả ép thành không tìm thấy — điều đó
    # chứng tỏ LLM ĐÃ được gọi, khác hẳn test 1).
    assert len(seen) == 1
    assert r["found"] is False
