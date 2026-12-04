"""API tìm kiếm tài liệu Tuần 3: POST /search.

Ánh xạ lỗi (theo mẫu Tuần 2):
- request sai (question rỗng, project_id lạ, top_k ngoài 1-10) -> 422
- DB không nối được -> 503
- lỗi phía embedding model -> 502
"""

from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException

from app.schemas import ALLOWED_PROJECTS, ChunkResult, SearchRequest, SearchResponse

# Nạp .env ở gốc w3-starter vào môi trường (file này nằm ở app/ nên
# gốc w3-starter là 1 nấc lên). Thiếu bước này thì code đọc
# os.environ sẽ không thấy DATABASE_URL / OPENAI_API_KEY dù .env
# đã ghi đúng — lỗi phát hiện khi chạy thật ngày 01/12/2026.
load_dotenv(Path(__file__).resolve().parents[1] / ".env")
from app.services.search import search_chunks

app = FastAPI(title="W3 semantic document search")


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
