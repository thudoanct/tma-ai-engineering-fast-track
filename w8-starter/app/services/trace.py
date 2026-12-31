"""Ngữ cảnh truy vết dùng chung giữa log, nhật ký và giám sát."""
from __future__ import annotations

import contextvars

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "request_id", default=None)
actor_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "actor", default=None)
client_ip_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "client_ip", default=None)
user_agent_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "user_agent", default=None)
request_started_var: contextvars.ContextVar[float | None] = (
    contextvars.ContextVar("request_started", default=None))
