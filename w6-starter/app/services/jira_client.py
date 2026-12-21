"""Client gọi mock Jira (cổng 8001) — chỉ đọc.

Mọi request đều kèm header X-Allowed-Project = project người hỏi
được phép xem. Đây là lớp chặn thứ hai: kể cả khi code phía agent
sơ suất, mock Jira vẫn trả 403 cho project trái quyền. (Header này
là cơ chế dạy học của kit, không phải xác thực production.)
"""

from __future__ import annotations

import os

import httpx

DEFAULT_BASE_URL = "http://127.0.0.1:8001"


class JiraUnavailable(Exception):
    """Không kết nối được mock Jira (thường là chưa bật server 8001)."""


class JiraAccessDenied(Exception):
    """Mock Jira trả 403 — project trái quyền."""


class JiraNotFound(Exception):
    """Mock Jira trả 404 — project/issue không tồn tại."""


class JiraClient:
    def __init__(self, base_url: str | None = None, transport=None):
        self.base_url = (
            base_url or os.getenv("MOCK_JIRA_URL", DEFAULT_BASE_URL)
        ).rstrip("/")
        self._transport = transport  # chỉ dùng trong test

    def _get(self, path: str, allowed_project: str):
        try:
            with httpx.Client(
                base_url=self.base_url,
                timeout=10.0,
                transport=self._transport,
                # Mock Jira chạy local: không đi qua proxy của hệ thống.
                trust_env=False,
            ) as client:
                resp = client.get(
                    path, headers={"X-Allowed-Project": allowed_project}
                )
        except httpx.HTTPError as exc:
            raise JiraUnavailable(str(exc)) from exc
        if resp.status_code == 403:
            raise JiraAccessDenied(path)
        if resp.status_code == 404:
            raise JiraNotFound(path)
        resp.raise_for_status()
        return resp.json()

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
