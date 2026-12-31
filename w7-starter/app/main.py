"""API Tuần 7: gia cố F01-F04 — auth thật, phân quyền, staging-ready.

Vòng đời đầy đủ (tạo nháp Jira+RAG ở draft -> submit ->
awaiting_review -> PM duyệt/từ chối -> revise về draft nếu bị từ chối
-> approved mới gửi mô phỏng, cổng duyệt 409, audit log), thêm:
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
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import ValidationError

from app.schemas import (
    ApproveRequest,
    AskRequest,
    AssignRequest,
    BulkApproveRequest,
    CommentRequest,
    CreateReportRequest,
    IssueDetailsArgs,
    ProjectInfoArgs,
    RejectRequest,
    ReviseRequest,
    ScheduleRequest,
    SprintIssuesArgs,
    ToolExecuteRequest,
)
from app.services import llm
from app.services.auth import AuthError, Principal, authenticate, load_token_table
from app.services.docs_evidence import gather_docs_with_status
from app.services.export import reports_to_xlsx
from app.services.jira_client import JiraAccessDenied, JiraClient, JiraNotFound, JiraUnavailable
from app.services.security import find_injection, is_secret_request, redact
from app.services.workflow import (
    ConflictError,
    NotFoundError,
    ReportStore,
    approve_report,
    assign_report,
    bulk_approve_reports,
    check_report_freshness,
    compare_with_previous,
    create_report,
    next_schedule_run,
    refresh_report,
    reject_report,
    revise_report,
    send_report,
    submit_report,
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
    # Kho chính PostgreSQL khi có DATABASE_URL; db_path truyền rõ
    # (test) hoặc không có DATABASE_URL thì SQLite dự phòng.
    if db_path is not None:
        store = ReportStore(db_path)
    elif os.getenv("DATABASE_URL", "").strip():
        store = ReportStore(database_url=os.getenv("DATABASE_URL").strip())
    else:
        store = ReportStore(os.getenv("REPORTS_DB", str(BASE / "reports.db")))
    jira_client = jira if jira is not None else JiraClient()
    draft_fn = llm_fn if llm_fn is not None else llm.draft_report
    tokens = load_token_table(token_table)
    app.state.store = store
    app.state.metrics = {"requests": 0, "total_latency_ms": 0.0, "by_status": {}}


    # Worker lịch tự tạo: tắt mặc định để demo không tạo báo cáo bất ngờ.
    # Bật bằng SCHEDULE_WORKER=1 ở staging; giành lượt trong kho chống
    # hai tiến trình tạo trùng. Không bật thì PM dùng nút chạy lượt đến hạn.
    if os.getenv("SCHEDULE_WORKER") == "1":
        def schedule_worker():
            while True:
                for project_id in ("ALPHA", "BETA", "GAMMA"):
                    try:
                        schedule = store.get_schedule(project_id)
                        if not schedule or not schedule["enabled"]:
                            continue
                        now = datetime.now().astimezone()
                        claimed = store.claim_due_schedule(
                            project_id, now.isoformat(),
                            next_schedule_run(schedule["weekday"],
                                              schedule["time_text"], now))
                        if claimed:
                            report = create_report(
                                store, project_id=project_id,
                                allowed_project=project_id, today=date.today(),
                                sprint_id=schedule["sprint_id"],
                                jira=jira_client, llm_fn=draft_fn,
                                manifest_path=manifest_path,
                                actor="schedule:worker",
                                usage_fn=(llm.get_last_usage
                                          if llm_fn is None else None))
                            store.audit(report["id"], "scheduled_created",
                                        "schedule:worker",
                                        f"project={project_id}")
                    except Exception as exc:  # worker không được làm sập API
                        logger.info(redact(json.dumps({
                            "event": "schedule_worker_error",
                            "project_id": project_id, "error": str(exc)})))
                time.sleep(60)

        threading.Thread(target=schedule_worker, daemon=True,
                         name="schedule-worker").start()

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

    def require_view_report(user: Principal, report: dict):
        # Stakeholder chỉ thấy bản đã gửi; bản nháp/chờ duyệt coi như
        # không có quyền xem, không lộ nội dung hay audit.
        if not user.can_view_report(report):
            raise HTTPException(
                status_code=403,
                detail="Không có quyền xem báo cáo này ở trạng thái hiện tại.")

    def require_pm(user: Principal, project_id: str):
        require_view(user, project_id)
        if user.role != "pm":
            raise HTTPException(
                status_code=403,
                detail="Chỉ PM mới tạo nháp/duyệt/gửi; viewer/stakeholder chỉ xem.")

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
        # report_store cho thấy kho đang dùng thật: postgresql là kho
        # chính, sqlite là dự phòng test/không DATABASE_URL.
        return {"status": "ok", "report_store": store.backend}

    @app.get("/me")
    def me(authorization: str | None = Header(default=None)):
        user = principal(authorization)
        return {"user": user.user, "role": user.role, "projects": list(user.projects)}

    @app.get("/metrics")
    def metrics(authorization: str | None = Header(default=None)):
        user = principal(authorization)
        if user.role == "stakeholder":
            raise HTTPException(status_code=403,
                                detail="Stakeholder chỉ xem báo cáo đã gửi.")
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

    def run_action(report_id, authorization, fn):
        user = principal(authorization)
        report = load_report(report_id)
        require_pm(user, report["project_id"])
        try:
            return public(fn(user))
        except NotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ConflictError as exc:
            raise HTTPException(status_code=409, detail=redact(str(exc)))

    def report_summary(report: dict) -> dict:
        waiting_hours = None
        sla_overdue = False
        if report["status"] == "awaiting_review":
            try:
                updated = datetime.fromisoformat(
                    str(report.get("updated_at")).replace("Z", "+00:00"))
                if updated.tzinfo is None:
                    updated = updated.replace(tzinfo=timezone.utc)
                waiting_hours = round(
                    (datetime.now(timezone.utc) - updated).total_seconds() / 3600, 1)
                sla_overdue = waiting_hours >= 24
            except (TypeError, ValueError):
                pass
        return redact({
            "id": report["id"], "project_id": report["project_id"],
            "status": report["status"], "reviewer": report["reviewer"],
            "reject_reason": report["reject_reason"],
            "revision": report["draft"].get("revision", 0),
            "assignee": report["draft"].get("assignee"),
            "creator": report["draft"].get("created_by"),
            "sprint_id": (report.get("evidence") or {}).get("sprint_id", 12),
            "blocker_count": len(((report.get("evidence") or {})
                                  .get("analysis") or {}).get("blockers", [])),
            "overdue_count": len(((report.get("evidence") or {})
                                  .get("analysis") or {}).get("overdue", [])),
            "missing_count": len((report.get("evidence") or {})
                                 .get("missing", [])),
            "freshness_changed": bool(
                report["draft"].get("freshness_changed")),
            "waiting_hours": waiting_hours, "sla_overdue": sla_overdue,
            "created_at": report["created_at"],
            "updated_at": report.get("updated_at"),
            "check_url": f'/reports/{report["id"]}',
        })

    def visible_query(user: Principal, status: str | None):
        """Stakeholder bị ép chỉ sent ngay ở tầng truy vấn."""
        if user.role == "stakeholder":
            if status not in (None, "sent"):
                return None  # lọc trạng thái chưa gửi: rỗng, không lộ
            return "sent"
        return status

    def _list_filters(user, *, status, q, assignee, mine, sla_overdue,
                      project_id, sprint_id, creator, created_from,
                      created_to, updated_from, updated_to, has_blocker,
                      has_overdue, missing_evidence, freshness_changed):
        """Chuẩn hóa bộ lọc danh sách; project ngoài token -> rỗng.

        Khoảng ngày nhận YYYY-MM-DD (UI) hoặc ISO đầy đủ; ngày kết
        thúc được cộng một ngày để lọc trọn ngày đó. Ngày hỏng -> 422.
        """
        def bound(value, end=False):
            if not value:
                return None
            try:
                parsed = date.fromisoformat(value)
            except ValueError:
                try:
                    datetime.fromisoformat(value.replace("Z", "+00:00"))
                except ValueError:
                    raise HTTPException(
                        status_code=422,
                        detail=f"Ngày lọc không hợp lệ: {value}")
                return value
            return (parsed + timedelta(days=1) if end else parsed).isoformat()
        cutoff = ((datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
                  if sla_overdue else None)
        return {
            "status": visible_query(user, status),
            "q": q.strip() if q else None,
            "assignee": user.user if mine else assignee,
            "sla_overdue_before": cutoff,
            "project_id": project_id if project_id in user.projects else (
                "__ngoai_quyen__" if project_id else None),
            "sprint_id": sprint_id, "creator": creator,
            "created_from": bound(created_from),
            "created_to": bound(created_to, end=True),
            "updated_from": bound(updated_from),
            "updated_to": bound(updated_to, end=True),
            "has_blocker": has_blocker, "has_overdue": has_overdue,
            "missing_evidence": missing_evidence,
            "freshness_changed": freshness_changed,
        }

    _STATUS_Q = Query(
        default=None,
        pattern="^(draft|awaiting_review|approved|rejected|sent)$")
    _SORT_Q = Query(
        default="priority",
        pattern="^(priority|waiting_longest|newest|oldest|updated_newest)$")

    @app.get("/reports")
    def list_reports(
            status: str | None = _STATUS_Q,
            q: str | None = Query(default=None, max_length=80),
            assignee: str | None = Query(default=None, max_length=64),
            mine: bool = Query(default=False),
            sla_overdue: bool = Query(default=False),
            project_id: str | None = Query(default=None, max_length=32),
            sprint_id: int | None = Query(default=None, ge=1, le=9999),
            creator: str | None = Query(default=None, max_length=64),
            created_from: str | None = Query(default=None, max_length=40),
            created_to: str | None = Query(default=None, max_length=40),
            updated_from: str | None = Query(default=None, max_length=40),
            updated_to: str | None = Query(default=None, max_length=40),
            has_blocker: bool = Query(default=False),
            has_overdue: bool = Query(default=False),
            missing_evidence: bool = Query(default=False),
            freshness_changed: bool = Query(default=False),
            sort: str = _SORT_Q,
            page: int = Query(default=1, ge=1, le=100000),
            page_size: int = Query(default=20, ge=1, le=100),
            authorization: str | None = Header(default=None)):
        """Danh sách PM: lọc/tìm/sắp xếp/phân trang phía server.

        Ví dụ hàng chờ của tôi quá hạn SLA, chờ lâu nhất trước:
        /reports?mine=true&sla_overdue=true&sort=waiting_longest
        Trả kèm facets đếm theo trạng thái. Viewer xem project mình;
        stakeholder bị ép chỉ sent ngay ở tầng truy vấn.
        """
        user = principal(authorization)
        if user.role == "stakeholder" and status not in (None, "sent"):
            return {"reports": [], "total": 0, "page": page,
                    "page_size": page_size, "total_pages": 0,
                    "facets": {name: 0 for name in (
                        "draft", "awaiting_review", "approved",
                        "rejected", "sent")}}
        filters = _list_filters(
            user, status=status, q=q, assignee=assignee, mine=mine,
            sla_overdue=sla_overdue, project_id=project_id,
            sprint_id=sprint_id, creator=creator,
            created_from=created_from, created_to=created_to,
            updated_from=updated_from, updated_to=updated_to,
            has_blocker=has_blocker, has_overdue=has_overdue,
            missing_evidence=missing_evidence,
            freshness_changed=freshness_changed)
        reports, total = store.query_reports(
            list(user.projects), sort=sort, page=page,
            page_size=page_size, **filters)
        facets = store.report_facets(list(user.projects), **filters)
        if user.role == "stakeholder":
            # Facet cũng chỉ được lộ số bản đã gửi.
            facets = {name: (count if name == "sent" else 0)
                      for name, count in facets.items()}
        return {
            "reports": [report_summary(r) for r in reports],
            "total": total, "page": page, "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size if total else 0,
            "facets": facets,
        }

    @app.get("/reports/export.xlsx")
    def export_reports(
            status: str | None = _STATUS_Q,
            q: str | None = Query(default=None, max_length=80),
            assignee: str | None = Query(default=None, max_length=64),
            mine: bool = Query(default=False),
            sla_overdue: bool = Query(default=False),
            project_id: str | None = Query(default=None, max_length=32),
            sprint_id: int | None = Query(default=None, ge=1, le=9999),
            creator: str | None = Query(default=None, max_length=64),
            created_from: str | None = Query(default=None, max_length=40),
            created_to: str | None = Query(default=None, max_length=40),
            updated_from: str | None = Query(default=None, max_length=40),
            updated_to: str | None = Query(default=None, max_length=40),
            has_blocker: bool = Query(default=False),
            has_overdue: bool = Query(default=False),
            missing_evidence: bool = Query(default=False),
            freshness_changed: bool = Query(default=False),
            sort: str = _SORT_Q,
            authorization: str | None = Header(default=None)):
        """Excel .xlsx theo đúng bộ lọc hiện tại, tối đa 5000 dòng."""
        user = principal(authorization)
        if user.role == "stakeholder" and status not in (None, "sent"):
            reports = []
        else:
            filters = _list_filters(
                user, status=status, q=q, assignee=assignee, mine=mine,
                sla_overdue=sla_overdue, project_id=project_id,
                sprint_id=sprint_id, creator=creator,
                created_from=created_from, created_to=created_to,
                updated_from=updated_from, updated_to=updated_to,
                has_blocker=has_blocker, has_overdue=has_overdue,
                missing_evidence=missing_evidence,
                freshness_changed=freshness_changed)
            reports, _total = store.query_reports(
                list(user.projects), sort=sort, page=1, page_size=5000,
                **filters)
        content = reports_to_xlsx([report_summary(r) for r in reports])
        return Response(
            content=content,
            media_type=("application/vnd.openxmlformats-officedocument."
                        "spreadsheetml.sheet"),
            headers={"Content-Disposition":
                     'attachment; filename="danh-sach-bao-cao.xlsx"'})

    @app.post("/reports/bulk-approve")
    def bulk_approve(req: BulkApproveRequest,
                     authorization: str | None = Header(default=None)):
        """Duyệt hàng loạt bản đã chọn; từng bản kiểm riêng, báo từng kết quả."""
        user = principal(authorization)
        if user.role != "pm":
            raise HTTPException(status_code=403,
                                detail="Chỉ PM mới duyệt hàng loạt.")
        allowed_ids = []
        results = []
        for report_id in req.report_ids:
            report = store.get(report_id)
            if report is None or not user.can_manage(report["project_id"]):
                results.append({"id": report_id, "ok": False, "status": None,
                                "error": "Không có quyền hoặc không tìm thấy."})
            else:
                allowed_ids.append(report_id)
        results.extend(bulk_approve_reports(store, allowed_ids, user.user))
        order = {report_id: i for i, report_id in enumerate(req.report_ids)}
        results.sort(key=lambda item: order[item["id"]])
        return {"results": redact(results),
                "approved": sum(1 for item in results if item["ok"]),
                "total": len(results)}

    @app.get("/schedules/{project_id}")
    def get_schedule(project_id: str,
                     authorization: str | None = Header(default=None)):
        user = principal(authorization)
        require_view(user, project_id)
        if user.role == "stakeholder":
            raise HTTPException(status_code=403,
                                detail="Stakeholder chỉ xem báo cáo đã gửi.")
        return {"schedule": store.get_schedule(project_id),
                "worker_enabled": os.getenv("SCHEDULE_WORKER") == "1",
                "note": "Lịch lưu trong app; worker nền chỉ chạy khi "
                        "SCHEDULE_WORKER=1, hoặc PM bấm chạy lượt đến hạn."}

    @app.put("/schedules")
    def put_schedule(req: ScheduleRequest,
                     authorization: str | None = Header(default=None)):
        user = principal(authorization)
        require_pm(user, req.project_id)
        schedule = store.save_schedule({
            "project_id": req.project_id, "enabled": req.enabled,
            "weekday": req.weekday, "time_text": req.time,
            "sprint_id": req.sprint_id,
            "next_run_at": next_schedule_run(req.weekday, req.time),
            "updated_by": user.user})
        return {"schedule": schedule}

    @app.post("/schedules/{project_id}/run-due")
    def run_due_schedule(project_id: str,
                         authorization: str | None = Header(default=None)):
        """Chạy một lượt lịch nếu đã đến hạn; giành lượt chống tạo trùng."""
        user = principal(authorization)
        require_pm(user, project_id)
        schedule = store.get_schedule(project_id)
        if not schedule or not schedule["enabled"]:
            return {"created": False, "reason": "Chưa bật lịch cho project này."}
        now = datetime.now().astimezone()
        claimed = store.claim_due_schedule(
            project_id, now.isoformat(),
            next_schedule_run(schedule["weekday"], schedule["time_text"], now))
        if claimed is None:
            return {"created": False, "reason": "Chưa đến hạn hoặc lượt đã được chạy.",
                    "next_run_at": schedule["next_run_at"]}
        report = create_report(
            store, project_id=project_id, allowed_project=project_id,
            today=date.today(), sprint_id=schedule["sprint_id"],
            jira=jira_client, llm_fn=draft_fn, manifest_path=manifest_path,
            actor=f"schedule:{user.user}",
            usage_fn=llm.get_last_usage if llm_fn is None else None)
        store.audit(report["id"], "scheduled_created", user.user,
                    f"project={project_id}")
        return {"created": True, "report": public(report),
                "next_run_at": claimed["next_run_at"]}

    @app.post("/reports/{report_id}/submit")
    def submit(report_id: str,
               authorization: str | None = Header(default=None)):
        return run_action(report_id, authorization,
                          lambda u: submit_report(store, report_id, u.user))

    @app.post("/reports/{report_id}/revise")
    def revise(report_id: str, req: ReviseRequest | None = None,
               authorization: str | None = Header(default=None)):
        return run_action(report_id, authorization,
                          lambda u: revise_report(store, report_id, u.user,
                                                  req.note if req else None))

    @app.get("/reports/{report_id}")
    def get_one(report_id: str,
                authorization: str | None = Header(default=None)):
        user = principal(authorization)
        report = load_report(report_id)
        require_view_report(user, report)
        return public(report)

    @app.post("/reports/{report_id}/freshness")
    def freshness(report_id: str,
                  authorization: str | None = Header(default=None)):
        """Kiểm tra bản chụp còn khớp Jira/RAG hiện tại không."""
        user = principal(authorization)
        report = load_report(report_id)
        require_view_report(user, report)
        try:
            return check_report_freshness(
                store, report_id, user.user, jira=jira_client,
                manifest_path=manifest_path)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=redact(str(exc)))

    @app.post("/reports/{report_id}/refresh")
    def refresh(report_id: str,
                authorization: str | None = Header(default=None)):
        """PM tạo lại nội dung draft/rejected từ dữ kiện mới."""
        user = principal(authorization)
        report = load_report(report_id)
        require_pm(user, report["project_id"])
        try:
            return public(refresh_report(
                store, report_id, user.user, jira=jira_client,
                llm_fn=draft_fn, manifest_path=manifest_path,
                usage_fn=llm.get_last_usage if llm_fn is None else None))
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=redact(str(exc)))
        except NotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ConflictError as exc:
            raise HTTPException(status_code=409, detail=redact(str(exc)))

    @app.post("/reports/{report_id}/assign")
    def assign(report_id: str, req: AssignRequest,
               authorization: str | None = Header(default=None)):
        user = principal(authorization)
        report = load_report(report_id)
        require_pm(user, report["project_id"])
        try:
            return public(assign_report(store, report_id, user.user,
                                        req.assignee))
        except ConflictError as exc:
            raise HTTPException(status_code=409, detail=redact(str(exc)))

    @app.get("/reports/{report_id}/comments")
    def comments(report_id: str,
                 authorization: str | None = Header(default=None)):
        user = principal(authorization)
        report = load_report(report_id)
        require_view_report(user, report)
        return {"comments": redact(store.list_comments(report_id))}

    @app.post("/reports/{report_id}/comments", status_code=201)
    def add_comment(report_id: str, req: CommentRequest,
                    authorization: str | None = Header(default=None)):
        user = principal(authorization)
        report = load_report(report_id)
        require_view_report(user, report)
        if is_secret_request(req.body):
            raise HTTPException(status_code=403,
                                detail="Không ghi secret vào bình luận.")
        comment = store.add_comment(report_id, user.user, user.role, req.body)
        store.audit(report_id, "commented", user.user, f"role={user.role}")
        return JSONResponse(status_code=201, content=redact(comment))

    @app.get("/reports/{report_id}/compare-previous")
    def compare_previous(report_id: str,
                         authorization: str | None = Header(default=None)):
        user = principal(authorization)
        report = load_report(report_id)
        require_view_report(user, report)
        return redact(compare_with_previous(store, report_id))

    @app.get("/reports/{report_id}/print", response_class=HTMLResponse)
    def print_report(report_id: str,
                     authorization: str | None = Header(default=None)):
        """Trang in thân thiện; trình duyệt In -> Lưu thành PDF."""
        import html as html_lib

        user = principal(authorization)
        report = load_report(report_id)
        require_view_report(user, report)
        sections = report["draft"].get("sections", {})
        names = {"progress": "Tiến độ", "blockers": "Đang bị chặn",
                 "risks": "Rủi ro", "actions": "Hành động tiếp theo",
                 "missing": "Thiếu bằng chứng"}
        body = "".join(
            f"<h2>{html_lib.escape(names.get(k, k))}</h2>"
            f"<p>{html_lib.escape(str(v)).replace(chr(10), '<br>')}</p>"
            for k, v in sections.items())
        page = f"""<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8">
<title>Báo cáo {html_lib.escape(report_id)}</title>
<style>body{{font-family:Arial,sans-serif;max-width:800px;margin:32px auto;
line-height:1.55;color:#222}}h1{{color:#6e1423}}h2{{color:#6e1423;
border-bottom:2px solid #c9a227;padding-bottom:4px}}@media print{{
button{{display:none}}body{{margin:12mm}}}}</style></head><body>
<button onclick="window.print()">In / Lưu thành PDF</button>
<h1>Báo cáo tuần {html_lib.escape(report['project_id'])}</h1>
<p>Mã: {html_lib.escape(report_id)} · Trạng thái:
{html_lib.escape(report['status'])} · Người duyệt:
{html_lib.escape(str(report.get('reviewer') or 'chưa duyệt'))}</p>
{body}<hr><p>Audit: {html_lib.escape(', '.join(
a['action'] + ' bởi ' + a['actor'] for a in store.audit_entries(report_id)))}
</p></body></html>"""
        return HTMLResponse(content=redact(page))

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
        if user.role == "stakeholder":
            raise HTTPException(
                status_code=403,
                detail="Stakeholder chỉ xem báo cáo đã gửi, không hỏi tài liệu.")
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
        if user.role == "stakeholder":
            raise HTTPException(
                status_code=403,
                detail="Stakeholder chỉ xem báo cáo đã gửi, không gọi tool.")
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
