"""Khuôn dữ kiện Tuần 5 — agent phân tích sprint (F02).

Ba khuôn tham số tool (GetProjectInfoArgs / GetSprintIssuesArgs /
GetIssueDetailsArgs) là nơi code kiểm tra lời gọi tool do model đề
xuất: model chỉ được *đề xuất* tên tool + tham số, code validate
bằng Pydantic rồi mới quyết định có thực thi hay không.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

ProjectKey = Literal["ALPHA", "BETA", "GAMMA"]


class GetProjectInfoArgs(BaseModel):
    project_key: ProjectKey


class GetSprintIssuesArgs(BaseModel):
    project_key: ProjectKey
    sprint_id: int = Field(ge=1)


class GetIssueDetailsArgs(BaseModel):
    issue_key: str = Field(pattern=r"^(ALPHA|BETA|GAMMA)-\d+$")


class AgentRequest(BaseModel):
    question: str = Field(min_length=1)
    # Project người hỏi được phép xem. Đây là danh tính người gọi,
    # lấy từ request của PM — TUYỆT ĐỐI không lấy từ lời model nói.
    allowed_project: ProjectKey
    # Ngày tham chiếu tính overdue. Để trống thì API dùng ngày hôm
    # nay; demo/test truyền ngày cố định để kết quả lặp lại được.
    today: date | None = None


class ToolTraceEntry(BaseModel):
    tool: str
    args: dict
    status: Literal["ok", "blocked", "error"]
    issue_keys: list[str] = []
    detail: str = ""


class AgentResponse(BaseModel):
    answer: str
    trace: list[ToolTraceEntry] = []
