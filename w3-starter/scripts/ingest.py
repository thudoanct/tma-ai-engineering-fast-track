"""Nạp 15 tài liệu trong kit vào pgvector.

Chạy từ trong thư mục w3-starter (đã chép vào gốc kit):
    python scripts\\ingest.py

Đọc data/documents/manifest.json ở gốc kit (thư mục cha của
w3-starter). Tài liệu trong kit là .md/.txt — đọc thẳng text; nếu
gặp .pdf thì dùng pypdf (slide nói PDF/TXT/Markdown, kit hiện chỉ
có .md/.txt, 0 file PDF — đã kiểm chứng 28/11/2026).
In số chunk từng tài liệu; kỳ vọng 15/15 tài liệu được nạp.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

# Nạp .env ở gốc w3-starter (scripts/ -> w3-starter là 1 nấc lên)
# trước khi store/embeddings đọc os.environ.
load_dotenv(Path(__file__).resolve().parents[1] / ".env")

from app.services.chunking import chunk_document  # noqa: E402
from app.services.embeddings import embed_texts, get_embedding_model  # noqa: E402
from app.services.ingest_sync import sync_document  # noqa: E402
from app.services.store import PgVectorStore  # noqa: E402


def read_text(path: Path) -> str:
    if path.suffix.lower() == ".pdf":
        from pypdf import PdfReader

        return "\n".join((p.extract_text() or "") for p in PdfReader(str(path)).pages)
    return path.read_text(encoding="utf-8")


def main() -> None:
    # File này nằm ở <gốc kit>/w3-starter/scripts/ingest.py nên gốc kit
    # là 2 nấc lên trên (scripts -> w3-starter -> gốc kit), không phải 1
    # nấc (1 nấc chỉ tới w3-starter, nơi không có thư mục data/).
    kit_root = Path(__file__).resolve().parents[2]
    manifest_path = kit_root / "data" / "documents" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    store = PgVectorStore()
    store.ensure_schema()
    model = get_embedding_model()
    total_docs = 0
    total_chunks = 0
    total_embedded = 0
    total_skipped = 0
    for entry in manifest:
        doc_path = kit_root / entry["path"]
        text = read_text(doc_path)
        chunks = chunk_document(text, entry["doc_id"], entry["project_id"])
        # Đồng bộ theo hash: chunk không đổi thì bỏ qua (không gọi API
        # tạo embedding lại), chunk cũ thừa thì xóa. Xem ingest_sync.py.
        result = sync_document(store, entry["doc_id"], chunks, model,
                               embed_texts)
        if not chunks:
            print(f"{entry['doc_id']}: 0 chunk — KIỂM TRA LẠI FILE RỖNG?")
            continue
        total_docs += 1
        total_chunks += len(chunks)
        total_embedded += result["embedded"]
        total_skipped += result["skipped"]
        print(f"{entry['doc_id']} ({entry['project_id']}): {len(chunks)} chunk(s)"
              f" — tạo embedding {result['embedded']},"
              f" bỏ qua {result['skipped']}, xóa cũ {result['deleted']}")
    print(f"Đã nạp: {total_docs}/{len(manifest)} tài liệu, {total_chunks} chunk"
          f" (tạo embedding {total_embedded}, bỏ qua {total_skipped}).")


if __name__ == "__main__":
    main()
