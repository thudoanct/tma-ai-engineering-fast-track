"""Mã truy vết dùng chung giữa log JSON và nhật ký nghiệp vụ."""
from __future__ import annotations

import contextvars

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "request_id", default=None)
actor_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "actor", default=None)
