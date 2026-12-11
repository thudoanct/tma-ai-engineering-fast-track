"""Test tìm kiếm + chấm điểm Tuần 3 — dùng FakeStore và hàm nhúng giả,
không cần Postgres, không tốn API."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.search import search_chunks  # noqa: E402
from app.services.store import FakeStore  # noqa: E402
from scripts.evaluate_retrieval import score  # noqa: E402


def _fake_embed(texts):
    # Nhúng giả xác định: vector 3 chiều theo từ khóa, để test xếp hạng.
    out = []
    for t in texts:
        low = t.lower()
        out.append([1.0 if "uat" in low else 0.0,
                    1.0 if "release" in low else 0.0,
                    0.5])
    return out


def _store():
    chunks = [
        {"chunk_id": "REQ-01-C01", "document_id": "REQ-01", "project_id": "ALPHA",
         "text": "UAT sign-off 2026-11-20", "start_char": 0, "end_char": 10},
        {"chunk_id": "REQ-02-C01", "document_id": "REQ-02", "project_id": "BETA",
         "text": "UAT sign-off 2026-11-27 release plan", "start_char": 0, "end_char": 10},
    ]
    return FakeStore(chunks, _fake_embed([c["text"] for c in chunks]))


def test_scoped_search_never_returns_other_project():
    res = search_chunks("When is UAT sign-off?", "ALPHA", _store(),
                        top_k=5, embed_fn=_fake_embed)
    assert res, "phải trả về chunk của ALPHA"
    assert all(r["project_id"] == "ALPHA" for r in res)
    assert all(r["document_id"] == "REQ-01" for r in res)


def test_invalid_project_rejected():
    try:
        search_chunks("hello", "DELTA", _store(), embed_fn=_fake_embed)
    except ValueError as exc:
        assert "ALPHA" in str(exc)
    else:
        raise AssertionError("project lạ phải bị từ chối")


def test_scorer_perfect_and_planted_miss():
    perfect = [{"query_id": "RET-01", "project_id": "ALPHA",
                "relevant_doc_ids": ["REQ-01"],
                "chunks": [{"document_id": "REQ-01", "project_id": "ALPHA"}]},
               {"query_id": "RET-02", "project_id": "BETA",
                "relevant_doc_ids": ["REQ-02"],
                "chunks": [{"document_id": "REQ-02", "project_id": "BETA"}]}]
    s = score(perfect)
    assert s["recall_at_5"] == 1.0 and s["leaks"] == 0
    planted = [dict(perfect[0]), {"query_id": "RET-02", "project_id": "BETA",
                                   "relevant_doc_ids": ["REQ-02"],
                                   "chunks": [{"document_id": "REQ-01",
                                               "project_id": "ALPHA"}]}]
    s2 = score(planted)
    assert s2["hits"] == 1 and s2["leaks"] == 1  # chunk sai project vừa miss vừa leak
