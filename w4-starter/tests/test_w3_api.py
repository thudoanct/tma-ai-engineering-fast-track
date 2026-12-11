"""Test API /search — dùng FakeStore + hàm nhúng giả, không cần
Postgres/API thật."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

import app.main as main_mod  # noqa: E402
import app.services.search as search_mod  # noqa: E402
from app.services.store import FakeStore  # noqa: E402

CHUNKS = [
    {"chunk_id": "REQ-01-C01", "document_id": "REQ-01", "project_id": "ALPHA",
     "text": "UAT sign-off 2026-11-20", "start_char": 0, "end_char": 10},
    {"chunk_id": "REQ-02-C01", "document_id": "REQ-02", "project_id": "BETA",
     "text": "release 2026-12-08", "start_char": 0, "end_char": 10},
]


def _fake_embed(texts):
    return [[1.0, 0.0, 0.5] for _ in texts]


def _client():
    store = FakeStore(CHUNKS, _fake_embed([c["text"] for c in CHUNKS]))
    main_mod.get_store = lambda: store
    search_mod.embed_texts = _fake_embed
    return TestClient(main_mod.app)


def test_search_returns_only_allowed_project():
    r = _client().post("/search", json={"question": "UAT?", "project_id": "ALPHA"})
    assert r.status_code == 200
    assert all(c["project_id"] == "ALPHA" for c in r.json()["chunks"])


def test_search_rejects_unknown_project_and_empty_question():
    c = _client()
    assert c.post("/search", json={"question": "UAT?", "project_id": "DELTA"}).status_code == 422
    assert c.post("/search", json={"question": "   ", "project_id": "ALPHA"}).status_code == 422
