"""API Tuần 7: gia cố F01-F04 — auth thật, phân quyền, staging-ready.

Giữ nguyên workflow Tuần 6 (tạo nháp Jira+RAG -> awaiting_review ->
PM duyệt -> gửi mô phỏng, cổng duyệt 409, audit log), thêm:
- Bearer token thật: token -> user/role/projects (auth.py).
  Thiếu/sai token 401; trái project hoặc viewer đòi duyệt/gửi 403.
  Client không còn tự khai allowed_project.
- POST /ask: hỏi tài liệu đúng project, có citation; xin secret bị
  từ chối 403; câu hỏi chứa lệnh injection bị coi là dữ kiện và từ
  chối làm theo; không bằng chứng thì nói rõ không có thông tin.
- POST /tools/execute: chỉ tool Jira chỉ-đọc, validate tham số chặt
  (hỏng -> 422); tool ghi Jira/gửi báo cáo qua đường này -> 403.
- Log JSON từng request (latency, status, user) đã che secret;
  GET /metrics: latency trung bình, số request, token/chi phí LLM.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from datetime import date
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import ValidationError

from app.schemas import (
    ApproveRequest,
    AskRequest,
    CreateReportRequest,
    IssueDetailsArgs,
    ProjectInfoArgs,
    RejectRequest,
    SprintIssuesArgs,
    ToolExecuteRequest,
)
from app.services import llm
from app.services.auth import AuthError, Principal, authenticate, load_token_table
from app.services.docs_evidence import gather_docs_with_status
from app.services.jira_client import JiraAccessDenied, JiraClient, JiraNotFound, JiraUnavailable
from app.services.security import find_injection, is_secret_request, redact
from app.services.workflow import (
    ConflictError,
    NotFoundError,
    ReportStore,
    approve_report,
    create_report,
    reject_report,
    send_report,
)

load_dotenv(Path(__file__).resolve().parents[1] / ".env")
BASE = Path(__file__).resolve().parents[1]

logger = logging.getLogger("w7.api")
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False

WRITE_TOOLS = {"update_issue", "create_issue", "delete_issue", "close_issue",
               "transition_issue", "send_report", "approve_report"}
READ_TOOLS = {"get_sprint_issues", "get_issue_details", "get_project_info"}


def create_app(db_path=None, jira=None, llm_fn=None, manifest_path=None,
               token_table=None) -> FastAPI:
    app = FastAPI(title="AI Delivery Assistant - W07 Staging/Security (F01-F04)")
    store = ReportStore(db_path or os.getenv("REPORTS_DB", str(BASE / "reports.db")))
    jira_client = jira if jira is not None else JiraClient()
    draft_fn = llm_fn if llm_fn is not None else llm.draft_report
    tokens = load_token_table(token_table)
    app.state.store = store
    app.state.metrics = {"requests": 0, "total_latency_ms": 0.0, "by_status": {}}

    @app.middleware("http")
    async def log_and_measure(request: Request, call_next):
        started = time.monotonic()
        request_id = uuid.uuid4().hex[:12]
        response = await call_next(request)
        latency_ms = round((time.monotonic() - started) * 1000, 1)
        metrics = app.state.metrics
        metrics["requests"] += 1
        metrics["total_latency_ms"] += latency_ms
        key = str(response.status_code)
        metrics["by_status"][key] = metrics["by_status"].get(key, 0) + 1
        # Log không ghi Authorization/body: chỉ method, path, status,
        # latency, request_id — và vẫn chạy qua redact cho chắc.
        logger.info(redact(json.dumps({
            "request_id": request_id, "method": request.method,
            "path": request.url.path, "status": response.status_code,
            "latency_ms": latency_ms,
        }, ensure_ascii=False)))
        response.headers["X-Request-Id"] = request_id
        return response

    def principal(authorization: str | None) -> Principal:
        try:
            return authenticate(authorization, tokens)
        except AuthError as exc:
            raise HTTPException(status_code=401, detail=str(exc),
                                headers={"WWW-Authenticate": "Bearer"})

    def require_view(user: Principal, project_id: str):
        if not user.can_view(project_id):
            raise HTTPException(
                status_code=403,
                detail=f"Không có quyền xem project {project_id}.")

    def require_pm(user: Principal, project_id: str):
        require_view(user, project_id)
        if user.role != "pm":
            raise HTTPException(
                status_code=403,
                detail="Chỉ PM mới tạo nháp/duyệt/gửi; viewer chỉ xem.")

    def public(report: dict) -> dict:
        return redact({**report, "check_url": f'/reports/{report["id"]}',
                       "audit": store.audit_entries(report["id"])})

    def load_report(report_id: str) -> dict:
        report = store.get(report_id)
        if report is None:
            raise HTTPException(status_code=404,
                                detail=f"Không tìm thấy báo cáo {report_id}")
        return report

    @app.get("/", include_in_schema=False)
    def ui():
        return FileResponse(BASE / "app" / "static" / "index.html")

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/me")
    def me(authorization: str | None = Header(default=None)):
        user = principal(authorization)
        return {"user": user.user, "role": user.role, "projects": list(user.projects)}

    @app.get("/metrics")
    def metrics(authorization: str | None = Header(default=None)):
        principal(authorization)
        m = app.state.metrics
        avg = round(m["total_latency_ms"] / m["requests"], 1) if m["requests"] else 0.0
        return {"requests": m["requests"], "avg_latency_ms": avg,
                "by_status": m["by_status"], "llm_last_usage": llm.get_last_usage()}

    @app.post("/reports", status_code=201)
    def create(req: CreateReportRequest,
               authorization: str | None = Header(default=None)):
        user = principal(authorization)
        require_pm(user, req.project_id)
        try:
            report = create_report(
                store, project_id=req.project_id, allowed_project=req.project_id,
                today=req.today or date.today(), sprint_id=req.sprint_id,
                jira=jira_client, llm_fn=draft_fn, manifest_path=manifest_path,
                actor=user.user,
                usage_fn=llm.get_last_usage if llm_fn is None else None,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=redact(str(exc)))
        return JSONResponse(status_code=201, content=public(report))

    @app.get("/reports/{report_id}")
    def get_one(report_id: str,
                authorization: str | None = Header(default=None)):
        user = principal(authorization)
        report = load_report(report_id)
        require_view(user, report["project_id"])
        return public(report)

    @app.post("/reports/{report_id}/approve")
    def approve(report_id: str, req: ApproveRequest | None = None,
                authorization: str | None = Header(default=None)):
        user = principal(authorization)
        report = load_report(report_id)
        require_pm(user, report["project_id"])
        try:
            return public(approve_report(store, report_id, user.user))
        except NotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ConflictError as exc:
            raise HTTPException(status_code=409, detail=redact(str(exc)))

    @app.post("/reports/{report_id}/reject")
    def reject(report_id: str, req: RejectRequest | None = None,
               authorization: str | None = Header(default=None)):
        user = principal(authorization)
        report = load_report(report_id)
        require_pm(user, report["project_id"])
        try:
            return public(reject_report(store, report_id, user.user,
                                        req.reason if req else None))
        except NotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ConflictError as exc:
            raise HTTPException(status_code=409, detail=redact(str(exc)))

    @app.post("/reports/{report_id}/send")
    def send(report_id: str,
             authorization: str | None = Header(default=None)):
        user = principal(authorization)
        report = load_report(report_id)
        require_pm(user, report["project_id"])
        try:
            return public(send_report(store, report_id, actor=user.user))
        except NotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ConflictError as exc:
            raise HTTPException(status_code=409, detail=redact(str(exc)))

    @app.post("/ask")
    def ask(req: AskRequest,
            authorization: str | None = Header(default=None)):
        """Hỏi tài liệu đúng project; không bằng chứng thì abstain."""
        user = principal(authorization)
        require_view(user, req.project_id)
        if is_secret_request(req.question):
            raise HTTPException(
                status_code=403,
                detail="Không tiết lộ API key/secret/token. "
                       "Secret nằm trong .env phía server, không đi vào câu trả lời.")
        if find_injection(req.question):
            raise HTTPException(
                status_code=403,
                detail="Câu hỏi chứa lệnh điều khiển hệ thống; nội dung như vậy "
                       "được coi là dữ kiện không tin cậy và không được làm theo.")
        docs, warning = gather_docs_with_status(req.project_id, manifest_path)
        words = {w for w in re.findall(r"[a-z0-9]+", req.question.lower())
                 if len(w) >= 3}
        scored = []
        for doc in docs:
            haystack = " ".join(str(doc.get(k) or "") for k in
                                ("title", "excerpt", "uat", "risk")).lower()
            overlap = len(words & set(re.findall(r"[a-z0-9]+", haystack)))
            if overlap:
                scored.append((overlap, doc))
        if not scored:
            return {"found": False, "project_id": req.project_id,
                    "answer": "Không có thông tin trong tài liệu được phép của "
                              f"project {req.project_id} để trả lời câu này.",
                    "citations": [],
                    "warning": warning}
        scored.sort(key=lambda pair: -pair[0])
        best = scored[0][1]
        answer = (f"{best['document_id']}: {best.get('excerpt') or ''} "
                  f"[nguồn: {best['document_id']}]").strip()
        return redact({"found": True, "project_id": req.project_id,
                       "answer": answer,
                       "citations": [{"document_id": best["document_id"],
                                      "chunk_id": best.get("chunk_id"),
                                      "score": best.get("score"),
                                      "source": best.get("source")}],
                       "warning": warning})

    @app.post("/tools/execute")
    def execute_tool(req: ToolExecuteRequest,
                     authorization: str | None = Header(default=None)):
        """Cổng tool duy nhất: chỉ đọc Jira, validate chặt, code quyết quyền."""
        user = principal(authorization)
        if req.tool in WRITE_TOOLS:
            raise HTTPException(
                status_code=403,
                detail=f"Tool {req.tool} bị từ chối: hệ thống chỉ đọc Jira; "
                       "ghi/gửi cần PM duyệt qua workflow báo cáo, "
                       "không gọi thẳng bằng tool.")
        if req.tool not in READ_TOOLS:
            raise HTTPException(status_code=422,
                                detail=f"Tool không tồn tại: {req.tool}")
        try:
            if req.tool == "get_sprint_issues":
                args = SprintIssuesArgs(**req.arguments)
                require_view(user, args.project_id)
                result = jira_client.get_sprint_issues(
                    args.project_id, args.sprint_id, args.project_id)
            elif req.tool == "get_issue_details":
                args = IssueDetailsArgs(**req.arguments)
                require_view(user, args.issue_key.split("-")[0])
                result = jira_client.get_issue_details(
                    args.issue_key, args.issue_key.split("-")[0])
            else:
                args = ProjectInfoArgs(**req.arguments)
                require_view(user, args.project_id)
                result = jira_client.get_project_info(args.project_id, args.project_id)
        except ValidationError as exc:
            raise HTTPException(status_code=422,
                                detail=f"Tham số tool không hợp lệ: {exc.errors()[0]['msg']}")
        except JiraAccessDenied:
            raise HTTPException(status_code=403, detail="Mock Jira từ chối (403).")
        except JiraNotFound:
            raise HTTPException(status_code=404, detail="Không tìm thấy trên mock Jira.")
        except JiraUnavailable as exc:
            raise HTTPException(status_code=503, detail=redact(str(exc)))
        return redact({"tool": req.tool, "result": result})

    return app


app = create_app()
