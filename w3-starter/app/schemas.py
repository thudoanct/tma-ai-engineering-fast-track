"""Khuôn dữ kiện Tuần 3 — theo slide 26-27 (Slide Package V12).

- Vào: câu hỏi + project_id (người hỏi chỉ được xem 1 project).
- Ra: top-5 chunk kèm metadata nguồn để trích dẫn ở Tuần 4.
- Tài liệu trong kit là .md/.txt, KHÔNG có số trang, nên vị trí nguồn
  được ghi bằng char offset (start_char/end_char) trong file gốc —
  không bịa số trang.
"""

from pydantic import BaseModel, Field

ALLOWED_PROJECTS = ("ALPHA", "BETA", "GAMMA")


class SearchRequest(BaseModel):
    question: str = Field(min_length=1)
    project_id: str
    top_k: int = Field(default=5, ge=1, le=10)


class ChunkResult(BaseModel):
    chunk_id: str
    document_id: str
    project_id: str
    text: str
    score: float
    start_char: int
    end_char: int


class SearchResponse(BaseModel):
    question: str
    project_id: str
    chunks: list[ChunkResult]
