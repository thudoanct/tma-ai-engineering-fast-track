"""API Tuần 6 (F03+F04): soạn nháp báo cáo tuần, PM duyệt mới được gửi.

Bấm Tạo nháp là hệ thống làm xong hết (gom Jira, gom tài liệu,
viết nháp, lưu kho) rồi mới trả nháp, nên POST /reports trả mã 201
nghĩa là "đã tạo xong", trạng thái awaiting_review chờ PM duyệt.
Gửi khi chưa duyệt -> 409.
"""
from __future__ import annotations

import os
from datetime import date
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse

from app.schemas import ApproveRequest, CreateReportRequest, RejectRequest
from app.services import llm
from app.services.jira_client import JiraClient
from app.services.workflow import (
    ConflictError, NotFoundError, ReportStore,
    approve_report, create_report, reject_report, send_report,
)

load_dotenv(Path(__file__).resolve().parents[1] / ".env")
BASE = Path(__file__).resolve().parents[1]


def create_app(db_path=None, jira=None, llm_fn=None, manifest_path=None) -> FastAPI:
    app = FastAPI(title="AI Delivery Assistant - W06 Weekly Report (F03/F04)")
    store = ReportStore(db_path or os.getenv("REPORTS_DB", str(BASE / "reports.db")))
    jira_client = jira if jira is not None else JiraClient()
    draft_fn = llm_fn if llm_fn is not None else llm.draft_report
    app.state.store = store

    def public(report: dict) -> dict:
        return {**report, "check_url": f'/reports/{report["id"]}',
                "audit": store.audit_entries(report["id"])}

    @app.get("/", include_in_schema=False)
    def ui():
        return FileResponse(BASE / "app" / "static" / "index.html")

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.post("/reports", status_code=201)
    def create(req: CreateReportRequest):
        try:
            report = create_report(
                store, project_id=req.project_id, allowed_project=req.allowed_project,
                today=req.today or date.today(), sprint_id=req.sprint_id,
                jira=jira_client, llm_fn=draft_fn, manifest_path=manifest_path,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        return JSONResponse(status_code=201, content=public(report))

    @app.get("/reports/{report_id}")
    def get_one(report_id: str):
        report = store.get(report_id)
        if report is None:
            raise HTTPException(status_code=404, detail=f"Không tìm thấy báo cáo {report_id}")
        return public(report)

    @app.post("/reports/{report_id}/approve")
    def approve(report_id: str, req: ApproveRequest):
        try:
            return public(approve_report(store, report_id, req.reviewer))
        except NotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc))

    @app.post("/reports/{report_id}/reject")
    def reject(report_id: str, req: RejectRequest):
        try:
            return public(reject_report(store, report_id, req.reviewer, req.reason))
        except NotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc))

    @app.post("/reports/{report_id}/send")
    def send(report_id: str):
        try:
            return public(send_report(store, report_id))
        except NotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc))

    return app


app = create_app()
