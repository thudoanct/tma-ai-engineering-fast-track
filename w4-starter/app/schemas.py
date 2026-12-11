"""Khuôn dữ kiện Tuần 3 + Tuần 4 — theo slide 26-29 (Slide Package V12).

Tuần 3 (giữ nguyên, tái dùng):
- Vào: câu hỏi + project_id (người hỏi chỉ được xem 1 project).
- Ra: top-5 chunk kèm metadata nguồn để trích dẫn ở Tuần 4.
- Tài liệu trong kit là .md/.txt, KHÔNG có số trang, nên vị trí nguồn
  được ghi bằng char offset (start_char/end_char) trong file gốc —
  không bịa số trang.

Tuần 4 (mới — F01, Grounded RAG):
- Vào: như Tuần 3 (question + project_id).
- Ra: câu trả lời + found + citations. Quy tắc "không bịa" nằm ngay
  trong schema: ``found`` mặc định False; ``citations`` mặc định rỗng.
  Một câu trả lời chỉ được coi là "tìm thấy" khi nó kèm ít nhất một
  citation trỏ đúng vào chunk đã đưa vào prompt — code trong
  app/services/rag.py ép điều này, model không tự quyết được.
- Citation ghi document_id + passage (nguyên văn đoạn đã dùng) để
  mentor đối chiếu 1-1; không ghi số trang vì kit không có số trang.
"""

from pydantic import BaseModel, Field, field_validator

ALLOWED_PROJECTS = ("ALPHA", "BETA", "GAMMA")

NOT_FOUND_TEXT = "This information is not in the project documents."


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


class Citation(BaseModel):
    document_id: str
    chunk_id: str
    passage: str


class GroundedAnswer(BaseModel):
    """Đáp án model trả về — đã validate bằng Pydantic trước khi dùng."""

    answer: str
    found: bool = False
    citations: list[Citation] = Field(default_factory=list)


class AskRequest(BaseModel):
    question: str = Field(min_length=1)
    project_id: str
    top_k: int = Field(default=5, ge=1, le=10)

    @field_validator("question")
    @classmethod
    def question_must_not_be_blank(cls, value: str) -> str:
        if not value or not value.strip():
            raise ValueError("question must not be empty")
        return value


class AskResponse(BaseModel):
    question: str
    project_id: str
    answer: str
    found: bool
    citations: list[Citation]
