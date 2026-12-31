"""Schema input Tuần 8: validate chặt, client không tự khai quyền.

- project_id chỉ nhận đúng một trong ALPHA/BETA/GAMMA; filter quá
  rộng kiểu "*", "ALPHA,BETA", "%" bị Pydantic chặn 422 (SEC-05).
- extra="forbid": gửi kèm allowed_project/role/user tự khai cũng bị
  chặn 422 — quyền chỉ lấy từ JWT phía server kiểm.
- Tham số tool hỏng (sai kiểu, thiếu, thừa trường) -> 422 (SEC-10).
- Đăng nhập/làm mới phiên (Patch 02) cũng khuôn chặt như trên.
"""
from __future__ import annotations

from datetime import date
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator

ProjectId = Literal["ALPHA", "BETA", "GAMMA"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginRequest(StrictModel):
    username: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{1,63}$")
    password: str = Field(min_length=1, max_length=200)
    # Patch 11: mã TOTP 6 số khi tài khoản bật MFA; để trống nếu chưa bật.
    mfa_code: str | None = Field(default=None, pattern=r"^\d{6}$")


class RefreshRequest(StrictModel):
    refresh_token: str = Field(min_length=10, max_length=512)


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


class ReviseRequest(StrictModel):
    note: str | None = Field(default=None, max_length=500)


class AskRequest(StrictModel):
    project_id: ProjectId
    question: str = Field(min_length=1, max_length=2000)


class SprintAskRequest(StrictModel):
    """F02: project mặc định chỉ là gợi ý; quyền lấy từ phiên đăng nhập."""

    project_id: ProjectId | None = None
    sprint_id: int = Field(default=12, ge=1, le=999)
    today: date | None = None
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


class CommentRequest(StrictModel):
    body: str = Field(min_length=1, max_length=1000)

    @field_validator("body")
    @classmethod
    def _strip_body(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Bình luận không được để trống")
        return value


class AssignRequest(StrictModel):
    assignee: str = Field(pattern=r"^[a-z0-9][a-z0-9._-]{1,63}$")


class BulkApproveRequest(StrictModel):
    report_ids: list[str] = Field(min_length=1, max_length=50)


class ScheduleRequest(StrictModel):
    project_id: ProjectId
    enabled: bool = True
    weekday: int = Field(ge=0, le=6)  # 0=thứ Hai ... 6=Chủ Nhật
    time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    sprint_id: int = Field(default=12, ge=1, le=999)


class UserAccessRequest(StrictModel):
    """Patch 07: quản trị cấp/thu hồi quyền kèm lý do bắt buộc."""

    role: Literal["pm", "viewer", "stakeholder", "admin"]
    projects: list[ProjectId] = Field(default_factory=list, max_length=3)
    disabled: bool = False
    reason: str = Field(min_length=3, max_length=500)

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 3:
            raise ValueError("Lý do thay đổi quyền không được để trống")
        return value

    @field_validator("projects")
    @classmethod
    def _unique_projects(cls, value: list) -> list:
        return list(dict.fromkeys(value))


class UserLockRequest(StrictModel):
    disabled: bool
    reason: str = Field(min_length=3, max_length=500)

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 3:
            raise ValueError("Lý do khóa/mở tài khoản không được để trống")
        return value


def safe_log_url(value: str) -> str:
    """Chỉ nhận link HTTPS CI/Railway; chặn javascript:/data: khi bấm."""
    text = str(value or "").strip()
    if not text:
        return ""
    parsed = urlparse(text)
    host = (parsed.hostname or "").lower()
    allowed = host in ("github.com", "railway.app") or host.endswith(
        (".github.com", ".railway.app", ".up.railway.app"))
    if parsed.scheme != "https" or not allowed:
        raise ValueError(
            "Link log chỉ nhận HTTPS của GitHub/Railway")
    return text


class DeploymentEventRequest(StrictModel):
    """Patch 08: ghi một lượt triển khai (CI hoặc quản trị ghi tay)."""

    environment: str = Field(default="staging", max_length=40)
    version: str = Field(default="", max_length=80)
    commit_sha: str = Field(default="", max_length=80)
    branch: str = Field(default="", max_length=120)
    status: Literal["running", "success", "failed"] = "success"
    detail: str = Field(default="", max_length=1000)
    log_url: str = Field(default="", max_length=500)
    steps: list[dict] = Field(default_factory=list, max_length=30)

    @field_validator("log_url")
    @classmethod
    def _safe_log_url(cls, value: str) -> str:
        return safe_log_url(value)

    @field_validator("steps")
    @classmethod
    def _safe_step_log_urls(cls, value: list[dict]) -> list[dict]:
        cleaned = []
        for step in value:
            if not isinstance(step, dict):
                raise ValueError("Mỗi bước triển khai phải là object")
            item = dict(step)
            if item.get("log_url"):
                item["log_url"] = safe_log_url(str(item["log_url"])[:500])
            cleaned.append(item)
        return cleaned


class ConfirmActionRequest(StrictModel):
    """Xác nhận rõ ràng cho quay lại bản cũ / khôi phục thử."""

    confirm: bool
    reason: str = Field(min_length=3, max_length=500)

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 3:
            raise ValueError("Lý do không được để trống")
        return value


class RestoreTestRequest(StrictModel):
    confirm: bool
    reason: str = Field(min_length=3, max_length=500)
    snapshot: dict | None = None
