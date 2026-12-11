"""Test bản nâng cấp ingest: bỏ qua chunk chưa đổi + xóa chunk thừa.

Không cần DB thật, không tốn API: dùng FakeStore và hàm tạo
embedding giả có đếm số lần được gọi.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.ingest_sync import content_hash, sync_document  # noqa: E402
from app.services.store import FakeStore  # noqa: E402

MODEL = "model-A"


def _chunk(cid, text):
    return {"chunk_id": cid, "document_id": "DOC-1", "project_id": "ALPHA",
            "text": text, "start_char": 0, "end_char": len(text)}


class CountingEmbed:
    """Hàm embedding giả: đếm tổng số text đã được gọi tạo embedding."""

    def __init__(self):
        self.texts_seen = 0

    def __call__(self, texts):
        self.texts_seen += len(texts)
        return [[float(len(t)), 1.0] for t in texts]


def test_first_sync_embeds_all_second_sync_skips_all():
    store = FakeStore([], [])
    embed = CountingEmbed()
    chunks = [_chunk("DOC-1-C01", "noi dung mot"), _chunk("DOC-1-C02", "noi dung hai")]
    r1 = sync_document(store, "DOC-1", [dict(c) for c in chunks], MODEL, embed)
    assert r1 == {"embedded": 2, "skipped": 0, "deleted": 0}
    assert embed.texts_seen == 2
    r2 = sync_document(store, "DOC-1", [dict(c) for c in chunks], MODEL, embed)
    assert r2 == {"embedded": 0, "skipped": 2, "deleted": 0}
    assert embed.texts_seen == 2  # lần 2 không gọi API thêm lần nào


def test_only_changed_chunk_is_reembedded():
    store = FakeStore([], [])
    embed = CountingEmbed()
    chunks = [_chunk("DOC-1-C01", "noi dung mot"), _chunk("DOC-1-C02", "noi dung hai")]
    sync_document(store, "DOC-1", [dict(c) for c in chunks], MODEL, embed)
    changed = [_chunk("DOC-1-C01", "noi dung mot"), _chunk("DOC-1-C02", "noi dung hai DA SUA")]
    r = sync_document(store, "DOC-1", changed, MODEL, embed)
    assert r == {"embedded": 1, "skipped": 1, "deleted": 0}
    assert embed.texts_seen == 3


def test_model_change_forces_full_reembed():
    store = FakeStore([], [])
    embed = CountingEmbed()
    chunks = [_chunk("DOC-1-C01", "noi dung mot")]
    sync_document(store, "DOC-1", [dict(chunks[0])], MODEL, embed)
    r = sync_document(store, "DOC-1", [dict(chunks[0])], "model-B", embed)
    assert r["embedded"] == 1 and r["skipped"] == 0
    assert content_hash("x", "model-A") != content_hash("x", "model-B")


def test_shrunk_document_deletes_stale_chunks():
    store = FakeStore([], [])
    embed = CountingEmbed()
    chunks = [_chunk("DOC-1-C01", "noi dung mot"), _chunk("DOC-1-C02", "noi dung hai")]
    sync_document(store, "DOC-1", [dict(c) for c in chunks], MODEL, embed)
    r = sync_document(store, "DOC-1", [_chunk("DOC-1-C01", "noi dung mot")],
                      MODEL, embed)
    assert r["deleted"] == 1
    assert store.document_hashes("DOC-1").keys() == {"DOC-1-C01"}


def test_empty_document_clears_its_chunks():
    store = FakeStore([], [])
    embed = CountingEmbed()
    sync_document(store, "DOC-1", [_chunk("DOC-1-C01", "noi dung mot")],
                  MODEL, embed)
    r = sync_document(store, "DOC-1", [], MODEL, embed)
    assert r == {"embedded": 0, "skipped": 0, "deleted": 1}
    assert store.document_hashes("DOC-1") == {}
