"""API Tuần 4: POST /ask (Grounded RAG, F01) + POST /search (Tuần 3, giữ nguyên).

Luồng /ask (theo slide 24 — Suggested chain):
auth/project filter -> top-k chunks (Tuần 3) -> grounded prompt
-> answer + citation -> evaluation (scripts/evaluate_rag.py).

Ánh xạ lỗi (theo mẫu Tuần 2):
- request sai (question rỗng, project_id lạ, top_k ngoài 1-10) -> 422
- DB không nối được -> 503
- lỗi phía embedding model / LLM -> 502
"""

from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException

from app.schemas import (
    ALLOWED_PROJECTS,
    AskRequest,
    AskResponse,
    ChunkResult,
    SearchRequest,
    SearchResponse,
)

# Nạp .env ở gốc w4-starter vào môi trường (file này nằm ở app/ nên
# gốc w4-starter là 1 nấc lên). Thiếu bước này thì code đọc
# os.environ sẽ không thấy DATABASE_URL / OPENAI_API_KEY dù .env
# đã ghi đúng — lỗi phát hiện khi chạy thật ngày 01/12/2026.
load_dotenv(Path(__file__).resolve().parents[1] / ".env")
from app.services.rag import ask_question  # noqa: E402
from app.services.search import search_chunks  # noqa: E402

app = FastAPI(title="W4 grounded RAG knowledge assistant")


def get_store():
    from app.services.store import PgVectorStore

    return PgVectorStore()


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/search", response_model=SearchResponse)
def search(payload: SearchRequest):
    if payload.project_id not in ALLOWED_PROJECTS:
        raise HTTPException(
            status_code=422,
            detail=f"project_id phải là một trong {ALLOWED_PROJECTS}",
        )
    try:
        store = get_store()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    try:
        results = search_chunks(payload.question, payload.project_id, store,
                                top_k=payload.top_k)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except RuntimeError as exc:  # embedding chưa cấu hình / lỗi phía model
        raise HTTPException(status_code=502, detail=str(exc))
    except Exception as exc:  # DB sập giữa chừng -> 503
        raise HTTPException(status_code=503, detail=f"search failed: {exc}")
    return SearchResponse(
        question=payload.question,
        project_id=payload.project_id,
        chunks=[ChunkResult(**r) for r in results],
    )


@app.post("/ask", response_model=AskResponse)
def ask(payload: AskRequest):
    if payload.project_id not in ALLOWED_PROJECTS:
        raise HTTPException(
            status_code=422,
            detail=f"project_id phải là một trong {ALLOWED_PROJECTS}",
        )
    try:
        store = get_store()
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    try:
        result = ask_question(payload.question, payload.project_id, store,
                              top_k=payload.top_k)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except RuntimeError as exc:  # embedding/LLM chưa cấu hình hoặc lỗi phía model
        raise HTTPException(status_code=502, detail=str(exc))
    except Exception as exc:  # DB sập giữa chừng -> 503
        raise HTTPException(status_code=503, detail=f"ask failed: {exc}")
    return AskResponse(
        question=payload.question,
        project_id=payload.project_id,
        answer=result["answer"],
        found=result["found"],
        citations=result["citations"],
    )
