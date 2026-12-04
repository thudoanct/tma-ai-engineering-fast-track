"""Lưu trữ + truy vấn pgvector — theo slide 27 và "Common Pitfall".

Quy tắc cứng: lọc quyền nằm NGAY TRONG câu truy vấn SQL
(WHERE project_id = ...), trước ORDER BY ... LIMIT. Không bao giờ
lấy top-k toàn cục rồi mới lọc trong Python — vừa rò rỉ, vừa làm
sai ngữ nghĩa "top-5 trong phạm vi được phép".

psycopg được import lười để test (dùng FakeStore) không cần DB.
"""

import os

SEARCH_SQL = """SELECT chunk_id, document_id, project_id, text,
       start_char, end_char,
       1 - (embedding <=> %s::vector) AS score
FROM chunks
WHERE project_id = %s
ORDER BY embedding <=> %s::vector
LIMIT %s"""


class PgVectorStore:
    """Store thật trên PostgreSQL + pgvector."""

    def __init__(self, database_url: str | None = None):
        self.database_url = database_url or os.environ.get("DATABASE_URL", "")
        if not self.database_url:
            raise RuntimeError("Chưa đặt DATABASE_URL trong .env.")

    def _connect(self):
        import psycopg

        return psycopg.connect(self.database_url)

    def ensure_schema(self) -> None:
        from app.services.embeddings import EMBEDDING_DIM

        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
                cur.execute(
                    f"""CREATE TABLE IF NOT EXISTS chunks (
                        chunk_id TEXT PRIMARY KEY,
                        document_id TEXT NOT NULL,
                        project_id TEXT NOT NULL,
                        text TEXT NOT NULL,
                        start_char INT NOT NULL,
                        end_char INT NOT NULL,
                        embedding vector({EMBEDDING_DIM}) NOT NULL
                    )"""
                )
            conn.commit()

    def clear_project(self, project_id: str) -> int:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM chunks WHERE project_id = %s", (project_id,))
                n = cur.rowcount
            conn.commit()
        return n

    def insert_chunks(self, chunks: list[dict], embeddings: list[list[float]]) -> int:
        with self._connect() as conn:
            with conn.cursor() as cur:
                for ch, emb in zip(chunks, embeddings):
                    cur.execute(
                        """INSERT INTO chunks
                           (chunk_id, document_id, project_id, text,
                            start_char, end_char, embedding)
                           VALUES (%s, %s, %s, %s, %s, %s, %s::vector)
                           ON CONFLICT (chunk_id) DO UPDATE SET
                             text = EXCLUDED.text,
                             embedding = EXCLUDED.embedding""",
                        (ch["chunk_id"], ch["document_id"], ch["project_id"],
                         ch["text"], ch["start_char"], ch["end_char"], emb),
                    )
            conn.commit()
        return len(chunks)

    def search(self, query_embedding: list[float], project_id: str,
               top_k: int = 5) -> list[dict]:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(SEARCH_SQL, (query_embedding, project_id,
                                         query_embedding, top_k))
                rows = cur.fetchall()
        return [
            {"chunk_id": r[0], "document_id": r[1], "project_id": r[2],
             "text": r[3], "start_char": r[4], "end_char": r[5],
             "score": float(r[6])}
            for r in rows
        ]


class FakeStore:
    """Store giả trong bộ nhớ cho test: cùng giao diện search(), lọc
    project TRƯỚC khi xếp hạng — để test bắt được lỗi rò rỉ."""

    def __init__(self, chunks: list[dict], embeddings: list[list[float]]):
        self._items = list(zip(chunks, embeddings))

    def search(self, query_embedding: list[float], project_id: str,
               top_k: int = 5) -> list[dict]:
        import math

        def cosine(a, b):
            dot = sum(x * y for x, y in zip(a, b))
            na = math.sqrt(sum(x * x for x in a)) or 1.0
            nb = math.sqrt(sum(y * y for y in b)) or 1.0
            return dot / (na * nb)

        scoped = [(c, e) for c, e in self._items if c["project_id"] == project_id]
        ranked = sorted(scoped, key=lambda ce: cosine(query_embedding, ce[1]),
                        reverse=True)[:top_k]
        return [{**c, "score": cosine(query_embedding, e)} for c, e in ranked]
