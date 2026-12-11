"""Test API /ask — dùng store giả + hàm ask giả, không cần Postgres/API thật."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient  # noqa: E402

import app.main as main_mod  # noqa: E402
from app.services.store import FakeStore  # noqa: E402

CHUNKS = [
    {"chunk_id": "REQ-01-C01", "document_id": "REQ-01", "project_id": "ALPHA",
     "text": "UAT sign-off date: 2026-11-20.", "start_char": 0, "end_char": 10},
]


def _client(ask_fn=None, store=None):
    main_mod.get_store = lambda: store or FakeStore(CHUNKS, [[1.0, 0.0]])
    if ask_fn is not None:
        main_mod.ask_question = ask_fn
    return TestClient(main_mod.app)


def _ok_ask(question, project_id, store, top_k=5):
    return {"answer": "The UAT sign-off date is 2026-11-20.", "found": True,
            "citations": [{"document_id": "REQ-01", "chunk_id": "REQ-01-C01",
                           "passage": "UAT sign-off date: 2026-11-20."}]}


def test_ask_returns_answer_with_citation():
    r = _client(ask_fn=_ok_ask).post(
        "/ask", json={"question": "What is the UAT sign-off date?",
                      "project_id": "ALPHA"})
    assert r.status_code == 200
    body = r.json()
    assert body["found"] is True
    assert body["citations"][0]["document_id"] == "REQ-01"


def test_ask_rejects_unknown_project_and_empty_question():
    c = _client(ask_fn=_ok_ask)
    assert c.post("/ask", json={"question": "UAT?",
                                "project_id": "DELTA"}).status_code == 422
    assert c.post("/ask", json={"question": "   ",
                                "project_id": "ALPHA"}).status_code == 422


def test_ask_maps_db_failure_to_503():
    def failing_store():
        raise RuntimeError("Chưa đặt DATABASE_URL trong .env.")

    main_mod.get_store = failing_store
    main_mod.ask_question = _ok_ask
    r = TestClient(main_mod.app).post(
        "/ask", json={"question": "UAT?", "project_id": "ALPHA"})
    assert r.status_code == 503


def test_ask_maps_llm_failure_to_502():
    def failing_ask(question, project_id, store, top_k=5):
        raise RuntimeError("OPENAI_API_KEY is not set in .env")

    r = _client(ask_fn=failing_ask).post(
        "/ask", json={"question": "UAT?", "project_id": "ALPHA"})
    assert r.status_code == 502
