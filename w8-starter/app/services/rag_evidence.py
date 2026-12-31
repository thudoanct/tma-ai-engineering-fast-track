"""Bằng chứng tài liệu qua RAG pgvector Tuần 3-4 (Combine Jira + RAG).

Câu truy vấn cố định về UAT/rủi ro/blocker được nhúng bằng cùng model
embedding Tuần 4, tìm chunk trong PostgreSQL/pgvector với lọc quyền
NGAY TRONG SQL (WHERE project_id = %s trước ORDER BY/LIMIT), trả về
cùng khuôn với docs_evidence: document_id làm citation, kèm chunk_id
+ score để trace kiểm chứng được.

Tuần 7: retry có giới hạn (RAG_MAX_ATTEMPTS, mặc định 3, backoff
tăng dần) cho lỗi embedding/db tạm thời; hết lượt thì ném exception
để docs_evidence rơi về manifest dự phòng và ghi rõ rag_unavailable.
Trích đoạn chunk là dữ kiện không tin cậy: dòng giống lệnh điều
khiển bị loại và gắn cờ injection_flags trước khi dùng (SEC-02).
"""
from __future__ import annotations

import os
import time

from app.services.retry import call_with_retry, env_float, env_int
from app.services.security import sanitize_untrusted_text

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
    client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"), timeout=15.0, max_retries=0)
    resp = client.embeddings.create(model=model, input=[text])
    return list(resp.data[0].embedding)


def _gather_once(project_id: str, limit: int,
                 query: str | None = None) -> list[dict]:
    database_url = os.environ.get("DATABASE_URL", "").strip()
    if not database_url:
        raise RuntimeError("Chưa đặt DATABASE_URL trong .env")
    import psycopg

    vec = _embed(query or QUERY)
    with psycopg.connect(database_url, connect_timeout=2) as conn:
        with conn.cursor() as cur:
            cur.execute(SEARCH_SQL, (vec, project_id, vec, limit))
            rows = cur.fetchall()
    out, seen = [], set()
    for chunk_id, document_id, pid, text, score in rows:
        if document_id in seen:
            continue
        seen.add(document_id)
        excerpt, flags = sanitize_untrusted_text(" ".join(str(text).split())[:500])
        out.append({
            "document_id": document_id,
            "project_id": pid,
            "title": document_id,
            "uat": None,
            "risk": None,
            "excerpt": excerpt,
            "chunk_id": chunk_id,
            "score": round(float(score), 3),
            "source": "rag_pgvector",
            "injection_flags": flags,
        })
    return out


def gather_docs_rag(project_id: str, limit: int = 3,
                    query: str | None = None) -> list[dict]:
    """Tìm chunk đúng project; thiếu cấu hình thì không retry vô ích,
    lỗi tạm thời thì thử lại có giới hạn rồi mới ném ra ngoài."""
    if not os.environ.get("DATABASE_URL", "").strip():
        raise RuntimeError("Chưa đặt DATABASE_URL trong .env")
    if not os.environ.get("OPENAI_EMBEDDING_MODEL", "").strip():
        raise RuntimeError("Chưa đặt OPENAI_EMBEDDING_MODEL trong .env")
    result, _attempts = call_with_retry(
        lambda: _gather_once(project_id, limit, query),
        max_attempts=env_int("RAG_MAX_ATTEMPTS", 3),
        base_delay=env_float("RAG_RETRY_BASE_DELAY", 0.2),
        retryable=(Exception,),
        sleep=time.sleep,
    )
    return result
