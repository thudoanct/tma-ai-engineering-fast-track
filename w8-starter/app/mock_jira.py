"""Mock Jira chỉ đọc đóng gói kèm w8-starter cho staging một lệnh.

Bản sao giao thức của kit (3 endpoint đọc, header X-Allowed-Project
là lớp chặn thứ hai), dữ kiện synthetic ở data/jira/issues.json.
Quyền người dùng thật do bearer token ở app chính quyết định trước
khi gọi sang đây; mock này không phải xác thực production.
Không có endpoint ghi nào: ghi Jira bị từ chối theo thiết kế.
"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException

app = FastAPI(title="Training Mock Jira (W7 bundled)", version="0.2")
_ISSUES_PATH = Path(__file__).resolve().parents[1] / "data" / "jira" / "issues.json"
ISSUES = json.loads(_ISSUES_PATH.read_text(encoding="utf-8"))
PROJECTS = {"ALPHA", "BETA", "GAMMA"}


def require_access(project: str, x_allowed_project: str | None):
    if project not in PROJECTS:
        raise HTTPException(404, "Project not found")
    if x_allowed_project != project:
        raise HTTPException(403, "Training access denied")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/projects/{project_key}")
def get_project_info(project_key: str,
                     x_allowed_project: str | None = Header(default=None)):
    require_access(project_key, x_allowed_project)
    return {"project_key": project_key,
            "issue_count": sum(x["project_id"] == project_key for x in ISSUES)}


@app.get("/projects/{project_key}/sprints/{sprint_id}/issues")
def get_sprint_issues(project_key: str, sprint_id: int,
                      x_allowed_project: str | None = Header(default=None)):
    require_access(project_key, x_allowed_project)
    return [i for i in ISSUES
            if i["project_id"] == project_key and i["sprint_id"] == sprint_id]


@app.get("/issues/{issue_key}")
def get_issue_details(issue_key: str,
                      x_allowed_project: str | None = Header(default=None)):
    found = next((i for i in ISSUES if i["issue_key"] == issue_key), None)
    if found is None:
        raise HTTPException(404, "Issue not found")
    require_access(found["project_id"], x_allowed_project)
    return found
