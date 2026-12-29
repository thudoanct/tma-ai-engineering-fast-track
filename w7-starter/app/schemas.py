"""Schema input Tuần 7: validate chặt, client không tự khai quyền.

- project_id chỉ nhận đúng một trong ALPHA/BETA/GAMMA; filter quá
  rộng kiểu "*", "ALPHA,BETA", "%" bị Pydantic chặn 422 (SEC-05).
- extra="forbid": gửi kèm allowed_project/role/user tự khai cũng bị
  chặn 422 — quyền chỉ lấy từ bearer token phía server.
- Tham số tool hỏng (sai kiểu, thiếu, thừa trường) -> 422 (SEC-10).
"""
from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ProjectId = Literal["ALPHA", "BETA", "GAMMA"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateReportRequest(StrictModel):
    project_id: ProjectId
    today: date | None = None
    sprint_id: int = Field(default=12, ge=1, le=999)


class ApproveRequest(StrictModel):
    # reviewer chỉ để tương thích demo cũ; server ghi người duyệt thật
    # từ bearer token, không tin giá trị client gửi.
    reviewer: str | None = Field(default=None, max_length=100)


class RejectRequest(StrictModel):
    reviewer: str | None = Field(default=None, max_length=100)
    reason: str | None = Field(default=None, max_length=500)


class AskRequest(StrictModel):
    project_id: ProjectId
    question: str = Field(min_length=1, max_length=2000)


class ToolExecuteRequest(StrictModel):
    tool: str = Field(min_length=1, max_length=64)
    arguments: dict = Field(default_factory=dict)


class SprintIssuesArgs(StrictModel):
    project_id: ProjectId
    sprint_id: int = Field(ge=1, le=999)


class IssueDetailsArgs(StrictModel):
    issue_key: str = Field(pattern=r"^(ALPHA|BETA|GAMMA)-\d+$")


class ProjectInfoArgs(StrictModel):
    project_id: ProjectId
