"""Luồng tìm kiếm: câu hỏi -> embedding -> store đã lọc theo project.

Hàm này không biết DB là thật hay giả: test truyền FakeStore + hàm
nhúng giả, chạy thật truyền PgVectorStore + embed_texts. Nhờ vậy
test chạy không tốn API, không cần Postgres.
"""

from app.schemas import ALLOWED_PROJECTS
from app.services.embeddings import embed_texts


def search_chunks(question: str, project_id: str, store, top_k: int = 5,
                  embed_fn=None, min_score: float = 0.0) -> list[dict]:
    # embed_fn=None -> dùng embed_texts thật, tra cứu lúc gọi hàm để
    # test có thể vá app.services.search.embed_texts bằng hàm giả.
    # min_score: ngưỡng similarity tối thiểu (cosine, thang -1..1).
    # Mặc định 0.0 = không lọc (giữ nguyên hành vi /search Tuần 3:
    # trả đủ top-k kèm score để người gọi tự nhìn). Luồng /ask truyền
    # ngưỡng thật vào (xem rag.py) để chunk quá yếu không tới được LLM.
    if embed_fn is None:
        embed_fn = embed_texts
    if project_id not in ALLOWED_PROJECTS:
        raise ValueError(f"project_id phải là một trong {ALLOWED_PROJECTS}")
    if not question or not question.strip():
        raise ValueError("question rỗng")
    query_vec = embed_fn([question.strip()])[0]
    results = store.search(query_vec, project_id, top_k=top_k)
    if min_score > 0:
        results = [c for c in results if c.get("score", 0.0) >= min_score]
    return results
