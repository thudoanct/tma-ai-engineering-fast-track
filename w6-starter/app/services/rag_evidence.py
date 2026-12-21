"""Bằng chứng tài liệu qua RAG pgvector Tuần 3-4 (đề Tuần 6: Combine Jira + RAG).

Câu truy vấn cố định về UAT/rủi ro/blocker được nhúng bằng cùng model
embedding Tuần 4, tìm chunk trong PostgreSQL/pgvector với lọc quyền
NGAY TRONG SQL (WHERE project_id = %s trước ORDER BY/LIMIT), trả về
cùng khuôn với docs_evidence để workflow không đổi: document_id làm
citation, kèm chunk_id + score để trace kiểm chứng được.
"""
from __future__ import annotations

import os

QUERY = "UAT sign-off deadline, project risk, blocker and release readiness"

SEARCH_SQL = """SELECT chunk_id, document_id, project_id, text,
       1 - (embedding <=> %s::vector) AS score
FROM chunks
WHERE project_id = %s
ORDER BY embedding <=> %s::vector
LIMIT %s"""


def _embed(text: str) -> list[float]:
    from openai import OpenAI

    model = os.environ.get("OPENAI_EMBEDDING_MODEL", "").strip()
    if not model:
        raise RuntimeError("Chưa đặt OPENAI_EMBEDDING_MODEL trong .env")
    client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"))
    resp = client.embeddings.create(model=model, input=[text])
    return list(resp.data[0].embedding)


def gather_docs_rag(project_id: str, limit: int = 3) -> list[dict]:
    """Tìm chunk đúng project trong pgvector; lỗi cấu hình/db thì ném
    exception để docs_evidence rơi về manifest dự phòng."""
    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url:
        raise RuntimeError("Chưa đặt DATABASE_URL trong .env")
    import psycopg

    vec = _embed(QUERY)
    with psycopg.connect(database_url, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute(SEARCH_SQL, (vec, project_id, vec, limit))
            rows = cur.fetchall()
    out, seen = [], set()
    for chunk_id, document_id, pid, text, score in rows:
        if document_id in seen:
            continue
        seen.add(document_id)
        out.append({
            "document_id": document_id,
            "project_id": pid,
            "title": document_id,
            "uat": None,
            "risk": None,
            "excerpt": " ".join(text.split())[:500],
            "chunk_id": chunk_id,
            "score": round(float(score), 3),
            "source": "rag_pgvector",
        })
    return out
