"""Retry có giới hạn dùng chung cho Jira/RAG (Tuần 7).

Chỉ thử lại lỗi tạm thời (timeout, mất kết nối, 429, 5xx) tối đa
``max_attempts`` lần, chờ tăng dần (backoff) giữa các lần. Hết lượt
thì ném lỗi cuối cùng để tầng trên fail-safe: ghi missing evidence,
không bịa dữ kiện, không treo vô hạn.
"""
from __future__ import annotations

import os
import time


def env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, str(default))))
    except ValueError:
        return default


def env_float(name: str, default: float) -> float:
    try:
        return max(0.0, float(os.getenv(name, str(default))))
    except ValueError:
        return default


def call_with_retry(fn, *, max_attempts: int, base_delay: float,
                    retryable: tuple[type[BaseException], ...],
                    sleep=time.sleep):
    """Gọi fn(), thử lại khi lỗi thuộc ``retryable``. Trả (kết quả, số lần thử)."""
    attempts = 0
    while True:
        attempts += 1
        try:
            return fn(), attempts
        except retryable:
            if attempts >= max_attempts:
                raise
            sleep(base_delay * (2 ** (attempts - 1)))
