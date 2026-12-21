from __future__ import annotations
from datetime import date
from pydantic import BaseModel, Field

class CreateReportRequest(BaseModel):
    project_id: str = Field(pattern=r"^(ALPHA|BETA|GAMMA)$")
    allowed_project: str = Field(pattern=r"^(ALPHA|BETA|GAMMA)$")
    today: date | None = None
    sprint_id: int = Field(default=12, ge=1)

class ApproveRequest(BaseModel):
    reviewer: str = Field(min_length=1)

class RejectRequest(BaseModel):
    reviewer: str = Field(min_length=1)
    reason: str | None = None
