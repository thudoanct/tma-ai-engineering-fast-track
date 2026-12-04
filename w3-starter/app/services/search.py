"""Luồng tìm kiếm: câu hỏi -> embedding -> store đã lọc theo project.

Hàm này không biết DB là thật hay giả: test truyền FakeStore + hàm
nhúng giả, chạy thật truyền PgVectorStore + embed_texts. Nhờ vậy
test chạy không tốn API, không cần Postgres.
"""

from app.schemas import ALLOWED_PROJECTS
from app.services.embeddings import embed_texts


def search_chunks(question: str, project_id: str, store, top_k: int = 5,
                  embed_fn=None) -> list[dict]:
    # embed_fn=None -> dùng embed_texts thật, tra cứu lúc gọi hàm để
    # test có thể vá app.services.search.embed_texts bằng hàm giả.
    if embed_fn is None:
        embed_fn = embed_texts
    if project_id not in ALLOWED_PROJECTS:
        raise ValueError(f"project_id phải là một trong {ALLOWED_PROJECTS}")
    if not question or not question.strip():
        raise ValueError("question rỗng")
    query_vec = embed_fn([question.strip()])[0]
    return store.search(query_vec, project_id, top_k=top_k)
