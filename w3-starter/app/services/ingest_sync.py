"""Đồng bộ chunk của một tài liệu vào store — bản nâng cấp chống
chạy lại ingest tốn kém và chống chunk rác còn sót.

Hai cơ chế:
1. Bỏ qua chunk chưa đổi: mỗi chunk được tính content_hash =
   SHA-256(tên model embedding + nội dung chunk). Lần chạy sau, chunk
   nào hash trùng với bản đã lưu thì KHÔNG gọi API tạo embedding và
   KHÔNG ghi lại. Tên model nằm trong hash nên khi đổi model, mọi
   chunk tự động bị coi là đã đổi và được tạo embedding lại toàn bộ
   (vector của hai model khác nhau không dùng chung được).
2. Xóa chunk thừa: chunk cũ của tài liệu mà lần cắt này không còn
   sinh ra nữa (tài liệu bị rút ngắn) sẽ bị xóa khỏi store, tránh
   dữ kiện rác còn sót lại được tìm thấy.

Hàng cũ từ trước bản nâng cấp có content_hash = NULL nên lần chạy
đầu tiên sau nâng cấp sẽ tạo embedding lại một lần, từ lần sau mới
bỏ qua được.
"""

import hashlib


def content_hash(text: str, model: str) -> str:
    return hashlib.sha256(f"{model}\n{text}".encode("utf-8")).hexdigest()


def sync_document(store, document_id: str, chunks: list[dict],
                  model: str, embed_fn) -> dict:
    """Đưa các chunk của một tài liệu về đúng trạng thái mới nhất.

    Trả về {"embedded": số chunk phải tạo embedding,
            "skipped": số chunk bỏ qua vì không đổi,
            "deleted": số chunk cũ bị xóa}."""
    for ch in chunks:
        ch["content_hash"] = content_hash(ch["text"], model)
    existing = store.document_hashes(document_id)
    new_ids = {ch["chunk_id"] for ch in chunks}
    stale = [cid for cid in existing if cid not in new_ids]
    deleted = store.delete_chunks(stale) if stale else 0
    changed = [ch for ch in chunks
               if existing.get(ch["chunk_id"]) != ch["content_hash"]]
    skipped = len(chunks) - len(changed)
    if changed:
        embeddings = embed_fn([ch["text"] for ch in changed])
        store.insert_chunks(changed, embeddings)
    return {"embedded": len(changed), "skipped": skipped, "deleted": deleted}
