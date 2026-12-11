"""Test chunking Tuần 3 — không cần DB, không tốn API."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.chunking import chunk_document  # noqa: E402

def _kit_root() -> Path | None:
    # Khi w3-starter đã chép vào gốc kit: thư mục cha của w3-starter
    # chính là gốc kit, tức 2 nấc lên trên từ file test này
    # (tests -> w3-starter -> gốc kit). Giữ thêm các đường dự phòng
    # để test vẫn chạy được trong môi trường của Muse.
    candidates = [
        Path(__file__).resolve().parents[2],
        Path(__file__).resolve().parents[1],
        Path("/home/hatch/workspace/tma-official-kit/AI_Engineering_Fast_Track_v12_Starter_Kit"),
    ]
    for c in candidates:
        if (c / "data/documents/manifest.json").exists():
            return c
    return None


def test_all_15_kit_docs_chunk_to_one_each():
    import pytest

    KIT_ROOT = _kit_root()
    if KIT_ROOT is None:
        pytest.skip("chưa chép w3-starter vào gốc kit nên không thấy manifest")
    manifest = json.loads((KIT_ROOT / "data/documents/manifest.json").read_text())
    assert len(manifest) == 15
    total = 0
    for entry in manifest:
        text = (KIT_ROOT / entry["path"]).read_text(encoding="utf-8")
        chunks = chunk_document(text, entry["doc_id"], entry["project_id"])
        assert len(chunks) == 1, entry["doc_id"]
        ch = chunks[0]
        assert ch["project_id"] == entry["project_id"]
        assert ch["document_id"] == entry["doc_id"]
        # Offset tái tạo đúng text gốc (không bịa vị trí nguồn).
        assert text[ch["start_char"]:ch["end_char"]] == ch["text"]
        total += 1
    assert total == 15


def test_long_text_splits_and_offsets_reconstruct():
    para = ("Câu này nói về UAT sign-off của dự án Alpha. " * 40).strip()
    text = "\n\n".join([para] * 6)  # ~6 đoạn dài, buộc phải cắt nhiều chunk
    chunks = chunk_document(text, "DOC-X", "ALPHA")
    assert len(chunks) >= 2
    for ch in chunks:
        assert len(ch["text"].split()) <= 550 + 80  # chunk + phần overlap mang theo
        assert text[ch["start_char"]:ch["end_char"]] == ch["text"]
        assert ch["chunk_id"].startswith("DOC-X-C")
    ids = [c["chunk_id"] for c in chunks]
    assert ids == sorted(set(ids)) and len(ids) == len(chunks)


def test_empty_document_gives_no_chunks():
    assert chunk_document("   \n\n  ", "DOC-E", "ALPHA") == []
    assert chunk_document("", "DOC-E", "ALPHA") == []
