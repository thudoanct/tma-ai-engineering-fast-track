"""Luồng RAG Tuần 4 (F01): câu hỏi -> retrieval Tuần 3 -> grounded LLM.

Quy tắc cứng — prompt không thay thế được code, nên ép bằng code:
1. Lọc quyền nằm trong retrieval (Tuần 3): search_chunks chỉ trả
   chunk đúng project_id, nên LLM không bao giờ thấy chunk trái quyền.
2. Ngưỡng similarity: chỉ chunk có score >= MIN_SCORE mới được tính
   là bằng chứng. Không còn chunk nào sau khi lọc (kho rỗng, hoặc
   mọi chunk đều yếu hơn ngưỡng) -> từ chối ngay KHÔNG gọi LLM: câu
   trả lời không tìm thấy là xác định (deterministic), không phụ
   thuộc model, và không tốn một lượt gọi API vô ích.
3. Citation phải trỏ đúng chunk đã đưa vào prompt: sau khi model trả
   về, chỉ giữ citation có (document_id, chunk_id) nằm trong evidence;
   citation lạ bị bỏ. Nếu model nói found=True mà không còn citation
   hợp lệ nào -> ép thành không tìm thấy (một đáp án đúng nhưng dẫn
   sai nguồn vẫn fail Gate 2 — citation support >= 90% — nên thà
   từ chối còn hơn trả lời không kiểm chứng được).

Hàm này không biết store/LLM là thật hay giả: test truyền FakeStore +
hàm giả, chạy thật truyền PgVectorStore + answer_with_evidence.
"""

import os

from app.schemas import NOT_FOUND_TEXT
from app.services.llm import answer_with_evidence
from app.services.search import search_chunks

# Ngưỡng similarity mặc định cho luồng /ask (cosine, thang -1..1).
# Chỉnh được bằng biến môi trường RAG_MIN_SCORE trong .env mà không
# cần sửa code. Căn cứ chọn 0.25 (đo bằng scripts/measure_scores.py
# trên 30 case gold, 10/12/2026): điểm top-1 nhóm answerable từ
# 0.29 đến 0.631, nhóm unanswerable cao nhất 0.28 — khoảng tách
# sạch chỉ rộng 0.01 nên không đuổi theo (overfit vào gold công
# khai); 0.25 là sàn bằng chứng yếu, thấp hơn điểm answerable yếu
# nhất một biên 0.04 cho case ẩn. Chi tiết: README_W4.md.
DEFAULT_MIN_SCORE = 0.25


def _resolve_min_score(min_score: float | None) -> float:
    if min_score is not None:
        return min_score
    raw = os.getenv("RAG_MIN_SCORE")
    if raw:
        try:
            return float(raw)
        except ValueError:
            pass
    return DEFAULT_MIN_SCORE


def ask_question(question: str, project_id: str, store, top_k: int = 5,
                 embed_fn=None, answer_fn=None,
                 min_score: float | None = None) -> dict:
    if answer_fn is None:
        answer_fn = answer_with_evidence
    chunks = search_chunks(question, project_id, store, top_k=top_k,
                           embed_fn=embed_fn,
                           min_score=_resolve_min_score(min_score))
    if not chunks:
        return {"answer": NOT_FOUND_TEXT, "found": False, "citations": []}

    evidence_ids = {(c["document_id"], c["chunk_id"]) for c in chunks}
    evidence_by_id = {(c["document_id"], c["chunk_id"]): c for c in chunks}
    grounded = answer_fn(question, chunks)

    valid_citations = []
    for cit in grounded.citations:
        key = (cit.document_id, cit.chunk_id)
        if key in evidence_ids:
            # Passage trả về phải là nguyên văn đoạn đã dùng: lấy lại
            # text gốc từ evidence thay vì tin model chép lại.
            src = evidence_by_id[key]
            valid_citations.append({
                "document_id": cit.document_id,
                "chunk_id": cit.chunk_id,
                "passage": src["text"],
            })

    if grounded.found and valid_citations:
        return {"answer": grounded.answer, "found": True,
                "citations": valid_citations}
    # Model nói tìm thấy nhưng không dẫn được nguồn thật, hoặc tự
    # nhận không tìm thấy -> trả lời không tìm thấy, không citation.
    return {"answer": NOT_FOUND_TEXT, "found": False, "citations": []}
