"""Client gọi mock Jira (cổng 8001) — chỉ đọc, retry có giới hạn.

Tuần 7: quyền người dùng do bearer token phía server quyết định
(app/services/auth.py) trước khi client này được gọi. Header
X-Allowed-Project gửi sang mock Jira chỉ còn là lớp chặn thứ hai
theo giao thức của kit: kể cả khi code phía trên sơ suất, mock Jira
vẫn trả 403 cho project trái quyền.

Retry: timeout/mất kết nối/429/5xx được thử lại tối đa
JIRA_MAX_ATTEMPTS lần (mặc định 3) với backoff tăng dần; 403/404
không thử lại. Hết lượt -> JiraUnavailable, workflow ghi missing
evidence, không bịa issue (SEC-08).
"""
from __future__ import annotations

import os
import time

import httpx

from app.services.retry import call_with_retry, env_float, env_int

DEFAULT_BASE_URL = "http://127.0.0.1:8001"


class JiraUnavailable(Exception):
    """Mock Jira không phản hồi sau số lần thử tối đa."""


class JiraAccessDenied(Exception):
    """Mock Jira trả 403 — project trái quyền."""


class JiraNotFound(Exception):
    """Mock Jira trả 404 — project/issue không tồn tại."""


class _RetryableStatus(Exception):
    def __init__(self, status_code: int):
        super().__init__(f"mock Jira trả {status_code}")
        self.status_code = status_code


class JiraClient:
    def __init__(self, base_url: str | None = None, transport=None,
                 max_attempts: int | None = None, base_delay: float | None = None,
                 timeout: float | None = None, sleep=time.sleep):
        self.base_url = (
            base_url or os.getenv("MOCK_JIRA_URL", DEFAULT_BASE_URL)
        ).rstrip("/")
        self._transport = transport  # chỉ dùng trong test
        self.max_attempts = max_attempts or env_int("JIRA_MAX_ATTEMPTS", 3)
        self.base_delay = (
            base_delay if base_delay is not None else env_float("JIRA_RETRY_BASE_DELAY", 0.2)
        )
        self.timeout = timeout or env_float("JIRA_TIMEOUT_SECONDS", 5.0)
        self._sleep = sleep
        self.last_attempts = 0

    def _get_once(self, path: str, allowed_project: str):
        with httpx.Client(
            base_url=self.base_url,
            timeout=self.timeout,
            transport=self._transport,
            trust_env=False,
        ) as client:
            resp = client.get(path, headers={"X-Allowed-Project": allowed_project})
        if resp.status_code == 403:
            raise JiraAccessDenied(path)
        if resp.status_code == 404:
            raise JiraNotFound(path)
        if resp.status_code == 429 or resp.status_code >= 500:
            raise _RetryableStatus(resp.status_code)
        resp.raise_for_status()
        return resp.json()

    def _get(self, path: str, allowed_project: str):
        try:
            result, attempts = call_with_retry(
                lambda: self._get_once(path, allowed_project),
                max_attempts=self.max_attempts,
                base_delay=self.base_delay,
                retryable=(httpx.TimeoutException, httpx.ConnectError,
                           httpx.NetworkError, _RetryableStatus),
                sleep=self._sleep,
            )
            self.last_attempts = attempts
            return result
        except (JiraAccessDenied, JiraNotFound):
            self.last_attempts = 1
            raise
        except Exception as exc:
            self.last_attempts = self.max_attempts
            raise JiraUnavailable(
                f"mock Jira không phản hồi sau {self.max_attempts} lần thử: {exc}"
            ) from exc

    def health(self) -> bool:
        """Kiểm tra mock Jira còn sống, một lượt ngắn, không retry
        để trang tổng quan không treo khi Jira tắt."""
        try:
            with httpx.Client(base_url=self.base_url, timeout=2.0,
                              transport=self._transport,
                              trust_env=False) as client:
                return client.get("/health").status_code == 200
        except Exception:
            return False

    def get_project_info(self, project_key: str, allowed_project: str) -> dict:
        return self._get(f"/projects/{project_key}", allowed_project)

    def get_sprint_issues(
        self, project_key: str, sprint_id: int, allowed_project: str
    ) -> list[dict]:
        return self._get(
            f"/projects/{project_key}/sprints/{sprint_id}/issues",
            allowed_project,
        )

    def get_issue_details(self, issue_key: str, allowed_project: str) -> dict:
        return self._get(f"/issues/{issue_key}", allowed_project)
