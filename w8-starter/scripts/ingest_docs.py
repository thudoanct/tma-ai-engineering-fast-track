"""Nạp tài liệu data/documents vào kho RAG pgvector (bảng chunks).

Dùng khi db trống, điển hình db Docker Compose mới dựng: chưa nạp
thì tạo nháp ghi rag_unavailable (UndefinedTable) và rơi về manifest
dự phòng. Chạy một lần sau khi Compose lên:

    docker compose exec app python scripts/ingest_docs.py

Chạy tay Cách B thì kho gốc kit đã có dữ liệu Tuần 3, không cần
chạy lại; chạy lại vẫn an toàn vì ghi đè theo chunk_id.
Mỗi tài liệu một chunk (tài liệu kit ngắn), embedding cùng model
OPENAI_EMBEDDING_MODEL trong .env như đường tìm kiếm rag_evidence.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")


def main() -> int:
    database_url = os.environ.get("DATABASE_URL", "").strip()
    model = os.environ.get("OPENAI_EMBEDDING_MODEL", "").strip()
    if not database_url or not model:
        print("Thiếu DATABASE_URL hoặc OPENAI_EMBEDDING_MODEL trong .env")
        return 1
    manifest = json.loads(
        (ROOT / "data" / "documents" / "manifest.json").read_text(encoding="utf-8")
    )
    docs = []
    for entry in manifest:
        text = (ROOT / entry["path"]).read_text(encoding="utf-8").strip()
        docs.append((entry, text))

    from openai import OpenAI

    client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"), timeout=30.0)
    resp = client.embeddings.create(
        model=model, input=[text for _entry, text in docs]
    )
    embeddings = [list(item.embedding) for item in resp.data]
    dim = len(embeddings[0])

    import psycopg

    with psycopg.connect(database_url, connect_timeout=5) as conn:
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
                    embedding vector({dim}) NOT NULL,
                    content_hash TEXT
                )"""
            )
            cur.execute(
                "ALTER TABLE chunks ADD COLUMN IF NOT EXISTS content_hash TEXT"
            )
            for (entry, text), emb in zip(docs, embeddings):
                chunk_id = f'{entry["doc_id"]}-chunk-0'
                content_hash = hashlib.sha256(
                    (model + text).encode("utf-8")
                ).hexdigest()
                cur.execute(
                    """INSERT INTO chunks
                       (chunk_id, document_id, project_id, text,
                        start_char, end_char, embedding, content_hash)
                       VALUES (%s,%s,%s,%s,0,%s,%s::vector,%s)
                       ON CONFLICT (chunk_id) DO UPDATE SET
                         document_id=EXCLUDED.document_id,
                         project_id=EXCLUDED.project_id,
                         text=EXCLUDED.text,
                         end_char=EXCLUDED.end_char,
                         embedding=EXCLUDED.embedding,
                         content_hash=EXCLUDED.content_hash""",
                    (chunk_id, entry["doc_id"], entry["project_id"],
                     text, len(text), emb, content_hash),
                )
        conn.commit()
    print(f"Đã nạp {len(docs)}/{len(docs)} tài liệu vào bảng chunks "
          f"(embedding {model}, {dim} chiều).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
