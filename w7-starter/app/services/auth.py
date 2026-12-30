"""Đăng nhập thật Tuần 7: bearer token -> người dùng, vai trò, project.

Thay cơ chế dạy học của kit (client tự khai allowed_project /
header X-Allowed-Project) bằng token phía server: client chỉ gửi
``Authorization: Bearer <token>``, server tự tra token ra người dùng,
vai trò (pm/viewer/stakeholder) và danh sách project được phép. Client không tự
khai quyền được nữa.

Cấu hình qua biến môi trường AUTH_TOKENS_JSON trong .env, ví dụ:
    AUTH_TOKENS_JSON={"<token>": {"user": "pm-alpha", "role": "pm",
                                   "projects": ["ALPHA"]}}
Token demo trong .env.example chỉ để chạy thử trên máy học viên,
không phải secret thật; staging thật phải đổi token khác và không
commit .env. Sai/thiếu token -> 401; đúng token nhưng trái
project/vai trò -> 403 (kiểm ở app/main.py bằng code).
"""
from __future__ import annotations

import hmac
import json
import os
from dataclasses import dataclass

# Token demo công khai cho máy học viên/demo lớp. Không bảo vệ được gì
# ngoài máy local; README dặn đổi khi đưa lên staging thật.
DEMO_TOKENS = {
    "pm-alpha-token-demo": {"user": "pm-alpha", "role": "pm", "projects": ["ALPHA"]},
    "viewer-alpha-token-demo": {"user": "viewer-alpha", "role": "viewer", "projects": ["ALPHA"]},
    "stakeholder-alpha-token-demo": {"user": "stakeholder-alpha", "role": "stakeholder", "projects": ["ALPHA"]},
    "pm-beta-token-demo": {"user": "pm-beta", "role": "pm", "projects": ["BETA"]},
    "pm-gamma-token-demo": {"user": "pm-gamma", "role": "pm", "projects": ["GAMMA"]},
}

ROLES = ("pm", "viewer", "stakeholder")


@dataclass(frozen=True)
class Principal:
    user: str
    role: str
    projects: tuple[str, ...]

    def can_view(self, project_id: str) -> bool:
        return project_id in self.projects

    def can_manage(self, project_id: str) -> bool:
        """Tạo nháp/duyệt/từ chối/gửi: chỉ PM của đúng project."""
        return self.role == "pm" and self.can_view(project_id)

    def can_view_report(self, report: dict) -> bool:
        """PM/viewer xem mọi trạng thái project mình; stakeholder
        (bên liên quan ngoài đội) chỉ xem báo cáo đã gửi."""
        if not self.can_view(str(report.get("project_id"))):
            return False
        return self.role != "stakeholder" or report.get("status") == "sent"


class AuthError(Exception):
    """Thiếu/sai bearer token (API trả 401)."""


def load_token_table(explicit: dict | None = None) -> dict:
    """Bảng token: ưu tiên tham số test, rồi AUTH_TOKENS_JSON, rồi demo."""
    if explicit is not None:
        return explicit
    raw = os.getenv("AUTH_TOKENS_JSON", "").strip()
    if raw:
        try:
            table = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RuntimeError("AUTH_TOKENS_JSON trong .env không phải JSON hợp lệ") from exc
        if not isinstance(table, dict) or not table:
            raise RuntimeError("AUTH_TOKENS_JSON phải là object token -> {user, role, projects}")
        return table
    return DEMO_TOKENS


def authenticate(authorization: str | None, token_table: dict) -> Principal:
    """Kiểm header Authorization: Bearer <token>. Sai -> AuthError."""
    if not authorization or not authorization.lower().startswith("bearer "):
        raise AuthError("Thiếu header Authorization: Bearer <token>")
    token = authorization[7:].strip()
    if not token:
        raise AuthError("Bearer token trống")
    for known, info in token_table.items():
        # So sánh hằng thời gian, tránh lộ token qua thời gian phản hồi.
        if hmac.compare_digest(token, str(known)):
            role = str(info.get("role", "viewer"))
            if role not in ROLES:
                role = "viewer"
            projects = tuple(str(p) for p in info.get("projects") or [])
            return Principal(user=str(info.get("user", "unknown")), role=role,
                             projects=projects)
    raise AuthError("Bearer token không hợp lệ")
