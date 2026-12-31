"""API Tuần 8: F01-F04 + đăng nhập JWT, phân quyền, staging-ready.

Vòng đời đầy đủ (tạo nháp Jira+RAG ở draft -> submit ->
awaiting_review -> PM khác duyệt/từ chối -> revise về draft nếu bị
từ chối -> approved mới gửi mô phỏng, cổng duyệt 409, audit log), thêm:
- Đăng nhập người dùng/mật khẩu (Patch 02): JWT HS256 hết hạn ngắn,
  mã làm mới xoay vòng lưu băm phía máy chủ, thu hồi một/mọi phiên,
  khóa tạm khi đăng nhập sai nhiều lần. Mã tĩnh demo Tuần 7 không
  còn dùng được. Thiếu/sai/hết hạn mã 401; trái quyền 403.
- Phân quyền vai trò/project/trạng thái ở máy chủ (Patch 03):
  người tạo không tự duyệt/từ chối, bên liên quan chỉ bản đã gửi,
  nhân viên xem/bình luận, PM/quản trị tạo/trình/duyệt/sửa/gửi.
- POST /ask: hỏi tài liệu đúng project, có citation; xin secret bị
  từ chối 403; câu hỏi chứa lệnh injection bị coi là dữ kiện và từ
  chối làm theo; không bằng chứng thì nói rõ không có thông tin.
- POST /tools/execute: chỉ tool Jira chỉ-đọc, validate tham số chặt
  (hỏng -> 422); tool ghi Jira/gửi báo cáo qua đường này -> 403.
- Log JSON từng request (latency, status, user) đã che secret;
  GET /metrics: latency trung bình, số request, token/chi phí LLM.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from pydantic import ValidationError

from app.schemas import (
    ApproveRequest,
    AskRequest,
    AssignRequest,
    BulkApproveRequest,
    CommentRequest,
    ConfirmActionRequest,
    CreateReportRequest,
    DeploymentEventRequest,
    IssueDetailsArgs,
    LoginRequest,
    ProjectInfoArgs,
    RefreshRequest,
    RejectRequest,
    RestoreTestRequest,
    ReviseRequest,
    ScheduleRequest,
    SprintAskRequest,
    SprintIssuesArgs,
    ToolExecuteRequest,
    UserAccessRequest,
    UserLockRequest,
)
from app.services import llm
from app.services.auth import (
    DEMO_USERS,
    PROJECTS,
    AuthError,
    Principal,
    UserAccount,
    authenticate,
    check_credentials,
    create_access_token,
    hash_refresh_token,
    load_jwt_secret,
    load_previous_jwt_secret,
    load_users,
    new_refresh_token,
)
from app.services.docs_evidence import gather_docs_with_status
from app.services.export import reports_to_xlsx, rows_to_xlsx
from app.services.jira_client import JiraAccessDenied, JiraClient, JiraNotFound, JiraUnavailable
from app.services.mfa_sso import (
    MfaSsoError,
    build_authorization_url,
    create_oidc_state,
    generate_pkce_pair,
    load_oidc_config,
    username_from_claims,
    verify_oidc_state,
    verify_totp_counter,
)
from app.services.monitoring import build_rollback_plan, evaluate_health
from app.services.quality import build_quality_center
from app.services.security import REMOVED_LINE, find_injection, is_secret_request, redact, sanitize_untrusted_text
from app.services.sprint_assistant import answer_sprint_question
from app.services.trace import actor_var, client_ip_var, request_id_var, request_started_var, user_agent_var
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

logger = logging.getLogger("w8.api")
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


WRITE_TOOLS = {"update_issue", "create_issue", "delete_issue", "close_issue",
               "transition_issue", "send_report", "approve_report"}
READ_TOOLS = {"get_sprint_issues", "get_issue_details", "get_project_info"}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


def create_app(db_path=None, jira=None, llm_fn=None, manifest_path=None,
               users=None, jwt_secret=None, access_ttl_seconds=None,
               refresh_ttl_seconds=None, max_failed_logins=None,
               lock_seconds=None, oidc_exchange=None) -> FastAPI:
    production_like = (
        os.getenv("APP_ENV", "").strip().lower()
        in ("staging", "production", "prod")
        or any(os.getenv(name, "").strip() for name in (
            "RAILWAY_ENVIRONMENT", "RAILWAY_PROJECT_ID",
            "RAILWAY_SERVICE_ID", "RAILWAY_PUBLIC_DOMAIN")))
    app = FastAPI(
        title="AI Delivery Assistant - W08 (F01-F04)",
        docs_url=None if production_like else "/docs",
        redoc_url=None if production_like else "/redoc",
        openapi_url=None if production_like else "/openapi.json")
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
    # Patch 02: tài khoản + bí mật ký từ môi trường; demo local chỉ
    # khi chưa đặt AUTH_USERS_JSON/JWT_SECRET (staging bắt buộc đặt).
    accounts, demo_users = load_users(users)
    secret, demo_secret = load_jwt_secret(jwt_secret)
    previous_secret = load_previous_jwt_secret()
    try:
        oidc_config = load_oidc_config()
    except MfaSsoError as exc:
        raise RuntimeError(str(exc)) from exc
    auth_config = {
        "access_ttl": access_ttl_seconds or _env_int(
            "AUTH_ACCESS_TTL_SECONDS", 900),
        "refresh_ttl": refresh_ttl_seconds or _env_int(
            "AUTH_REFRESH_TTL_SECONDS", 8 * 3600),
        "max_failed": max_failed_logins or _env_int(
            "AUTH_MAX_FAILED_LOGINS", 5),
        "lock_seconds": lock_seconds or _env_int(
            "AUTH_LOCK_SECONDS", 300),
        "demo_mode": demo_users and demo_secret,
    }
    app.state.store = store
    app.state.accounts = accounts
    app.state.auth_config = auth_config
    app.state.metrics = {"requests": 0, "total_latency_ms": 0.0,
                         "by_status": {}, "by_feature": {},
                         "latency_samples": []}
    # Cache nhẹ một tiến trình cho tổng hợp giám sát 5 giây; khóa
    # gồm vai trò/project để không rò số liệu chéo quyền.
    app.state.monitoring_cache = {}
    app.state.cache_stats = {"hits": 0, "misses": 0}
    app.state.oidc_flows = {}  # state -> {verifier, nonce, expires_at}
    app.state.rate_limits = {}  # (bucket,user,ip) -> [epoch giây]

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request, exc):
        return JSONResponse(status_code=422, content={
            "detail": "Dữ liệu gửi lên sai khuôn; kiểm tra lại các ô nhập."})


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
                        now = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))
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
                            # Patch 05: lịch chỉ tạo bản CHỜ DUYỆT,
                            # không tự duyệt/tự gửi.
                            _record_report_ai(report, "schedule:worker")
                            report = submit_report(
                                store, report["id"], "schedule:worker")
                            store.audit(report["id"], "scheduled_created",
                                        "schedule:worker",
                                        f"project={project_id} "
                                        "status=awaiting_review")
                            store.record_schedule_result(
                                project_id, "created_awaiting_review",
                                report_id=report["id"])
                    except Exception as exc:  # worker không được làm sập API
                        try:
                            store.record_schedule_result(
                                project_id, "error", error=str(exc))
                        except Exception:
                            pass
                        logger.info(redact(json.dumps({
                            "event": "schedule_worker_error",
                            "project_id": project_id, "error": str(exc)})))
                time.sleep(60)

        threading.Thread(target=schedule_worker, daemon=True,
                         name="schedule-worker").start()

    @app.exception_handler(Exception)
    async def unhandled_error(_request, exc):
        # Lỗi không lường trước: log JSON có mã truy vết, trả thông
        # báo chung chung không lộ chi tiết nội bộ/bí mật.
        try:
            store.record_system_event(
                "unhandled_error", type(exc).__name__, level="error",
                component="api", actor=actor_var.get(), status_code=500,
                metadata={"path": _request.url.path,
                          "method": _request.method})
        except Exception:
            pass
        logger.error(redact(json.dumps({
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": "error", "event": "unhandled_error",
            "trace_id": request_id_var.get(),
            "request_id": request_id_var.get(),
            "actor": actor_var.get(), "error": type(exc).__name__,
        }, ensure_ascii=False)))
        return JSONResponse(status_code=500, content={
            "detail": "Máy chủ gặp lỗi; thử lại sau. Mã truy vết: "
                      f"{request_id_var.get() or 'không có'}"})

    def _log_actor(request: Request):
        # Người thực hiện cho log: kiểm chữ ký JWT (không chỉ đọc
        # nội dung) để log không bị giả mạo tên người dùng.
        try:
            return authenticate(
                request.headers.get("authorization"), secret,
                previous_secret=previous_secret).user
        except Exception:
            return actor_var.get()

    @app.middleware("http")
    async def log_and_measure(request: Request, call_next):
        started = time.monotonic()
        request_id = uuid.uuid4().hex[:16]
        request_id_var.set(request_id)
        request_started_var.set(started)
        actor_var.set(None)
        forwarded = request.headers.get("x-forwarded-for", "")
        client_ip = (forwarded.split(",")[0].strip()
                     if os.getenv("TRUST_PROXY") == "1" and forwarded
                     else (request.client.host if request.client else None))
        client_ip_var.set(client_ip)
        user_agent_var.set((request.headers.get("user-agent") or "")[:240]
                           or None)
        content_length = request.headers.get("content-length")
        max_body = _env_int("MAX_REQUEST_BODY_BYTES", 5_000_000)
        if content_length and content_length.isdigit() \
                and int(content_length) > max_body:
            return JSONResponse(status_code=413, content={
                "detail": "Dữ liệu gửi lên quá lớn."},
                headers={"X-Request-Id": request_id,
                         "X-Trace-Id": request_id,
                         "X-Content-Type-Options": "nosniff",
                         "Cache-Control": "no-store"})
        try:
            response = await call_next(request)
        except Exception:
            latency_ms = round((time.monotonic() - started) * 1000, 1)
            try:
                store.record_system_event(
                    "http_exception", "Yêu cầu gây lỗi máy chủ",
                    level="error", component="api",
                    actor=_log_actor(request), status_code=500,
                    duration_ms=latency_ms,
                    metadata={"method": request.method,
                              "path": request.url.path})
            except Exception:
                pass
            raise
        latency_ms = round((time.monotonic() - started) * 1000, 1)
        metrics = app.state.metrics
        metrics["requests"] += 1
        metrics["total_latency_ms"] += latency_ms
        key = str(response.status_code)
        metrics["by_status"][key] = metrics["by_status"].get(key, 0) + 1
        route = request.scope.get("route")
        feature = getattr(route, "path", request.url.path)
        bucket = metrics["by_feature"].setdefault(
            feature, {"requests": 0, "errors": 0,
                      "total_latency_ms": 0.0, "max_latency_ms": 0.0,
                      "samples": []})
        bucket["requests"] += 1
        bucket["errors"] += int(response.status_code >= 400)
        bucket["total_latency_ms"] += latency_ms
        bucket["max_latency_ms"] = max(bucket["max_latency_ms"], latency_ms)
        bucket["samples"] = (bucket["samples"] + [latency_ms])[-500:]
        metrics["latency_samples"] = (
            metrics["latency_samples"] + [latency_ms])[-1000:]
        if response.status_code >= 400 or latency_ms >= 1000:
            try:
                store.record_system_event(
                    "http_error" if response.status_code >= 400
                    else "slow_request",
                    f"{request.method} {feature} -> "
                    f"{response.status_code}",
                    level=("error" if response.status_code >= 500 else
                           "warning"), component="api",
                    actor=_log_actor(request),
                    status_code=response.status_code,
                    duration_ms=latency_ms,
                    metadata={"method": request.method, "feature": feature})
            except Exception:
                pass
        # Log JSON không ghi Authorization/body/mật khẩu: chỉ thời
        # gian, mức, mã truy vết, người thực hiện (nếu đã xác thực),
        # method, path, status, latency — và vẫn qua redact.
        logger.info(redact(json.dumps({
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": "warning" if response.status_code >= 400 else "info",
            "event": "http_request",
            "trace_id": request_id, "request_id": request_id,
            "actor": _log_actor(request),
            "method": request.method, "path": request.url.path,
            "client_ip": client_ip, "user_agent": user_agent_var.get(),
            "status": response.status_code, "latency_ms": latency_ms,
        }, ensure_ascii=False)))
        response.headers["X-Request-Id"] = request_id
        response.headers["X-Trace-Id"] = request_id
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; "
            "form-action 'self'")
        if request.url.path != "/":
            response.headers.setdefault("Cache-Control", "no-store")
        if production_like:
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains")
        return response

    # --- Patch 07: quyền hiệu lực = cấu hình nền + ghi đè runtime ---
    def effective_account(username: str):
        """Trả (tài khoản hiệu lực, ghi đè hoặc None, bị khóa không).

        AUTH_USERS_JSON/demo là nền giữ mật khẩu + quyền gốc; quản
        trị thay đổi lưu ở user_overrides và áp dụng ngay ở mọi yêu
        cầu (không tin vai trò/project ghi trong JWT cũ).
        """
        base = accounts.get(username)
        if base is None:
            return None, None, False
        override = store.get_user_override(username)
        if not override:
            return base, None, False
        role = override["role"] if override["role"] in (
            "pm", "viewer", "stakeholder", "admin") else base.role
        projects = tuple(p for p in override["projects"]
                         if p in PROJECTS)
        if role == "admin" and not projects:
            projects = PROJECTS
        account = UserAccount(username=base.username,
                              password_hash=base.password_hash,
                              role=role, projects=projects,
                              mfa_secret=base.mfa_secret,
                              sso_subjects=base.sso_subjects)
        return account, override, bool(override["disabled"])

    def effective_accounts() -> dict:
        return {name: effective_account(name)[0] for name in accounts}

    def audit_system(action, actor, detail="", *, project_id=None,
                     result=None, report_id=None, target_type=None,
                     target_id=None, metadata=None, before=None,
                     after=None, reason=None):
        try:
            store.audit(report_id, action, actor, detail,
                        project_id=project_id, result=result,
                        request_id=request_id_var.get(),
                        target_type=target_type, target_id=target_id,
                        metadata=metadata, before=before, after=after,
                        reason=reason)
        except Exception:
            # Nhật ký lỗi không được làm sập nghiệp vụ chính; log kỹ
            # thuật vẫn ghi yêu cầu kèm mã truy vết.
            logger.error(redact(json.dumps({
                "event": "audit_write_failed", "action": action,
                "trace_id": request_id_var.get()})))


    def _monitoring_scope(user):
        """Admin toàn hệ thống; PM chỉ project mình + sự kiện của mình."""
        if user.is_admin:
            return None, None
        return tuple(user.projects), user.user

    def _rate_limit(user, bucket: str, limit: int, window_seconds=60):
        """Giới hạn lạm dụng một tiến trình theo người dùng + IP.

        Đủ cho dùng thử nội bộ; quy mô nhiều instance cần bộ đếm tập
        trung. Vượt giới hạn trả 429 kèm Retry-After, không gọi AI/Jira.
        """
        now = time.time()
        key = (bucket, user.user, client_ip_var.get() or "unknown")
        hits = [t for t in app.state.rate_limits.get(key, [])
                if now - t < window_seconds]
        if len(hits) >= limit:
            retry_after = max(1, int(window_seconds - (now - hits[0])) + 1)
            audit_system("rate_limited", user.user,
                         f"bucket={bucket} limit={limit}/{window_seconds}s",
                         result="blocked")
            raise HTTPException(
                status_code=429,
                detail="Bạn thao tác quá nhanh; chờ một lúc rồi thử lại.",
                headers={"Retry-After": str(retry_after)})
        hits.append(now)
        app.state.rate_limits[key] = hits

    def _feature_latency() -> list[dict]:
        rows = []
        for feature, b in app.state.metrics["by_feature"].items():
            samples = sorted(b["samples"])
            p95 = (samples[min(len(samples)-1, int(len(samples)*0.95))]
                   if samples else None)
            rows.append({
                "feature": feature, "requests": b["requests"],
                "errors": b["errors"],
                "error_rate": round(b["errors"]/b["requests"], 4)
                if b["requests"] else 0,
                "avg_latency_ms": round(
                    b["total_latency_ms"]/b["requests"], 1)
                if b["requests"] else 0,
                "p95_latency_ms": p95,
                "max_latency_ms": b["max_latency_ms"]})
        return sorted(rows, key=lambda r: -r["requests"])

    def _record_ai(feature, actor, project_id, *, usage=None,
                   status="success", error_type=None, citation_count=None,
                   answer_found=None, latency_ms=None, metadata=None):
        usage = usage or {}
        try:
            store.record_ai_usage(
                feature, model=usage.get("model"), actor=actor,
                project_id=project_id, status=status,
                error_type=error_type,
                prompt_tokens=usage.get("prompt_tokens"),
                completion_tokens=usage.get("completion_tokens"),
                estimated_cost_usd=usage.get("estimated_cost_usd"),
                latency_ms=(latency_ms if latency_ms is not None
                            else usage.get("latency_ms")),
                citation_count=citation_count,
                answer_found=answer_found, metadata=metadata)
        except Exception:
            logger.error(redact(json.dumps({
                "event": "ai_usage_write_failed", "feature": feature,
                "trace_id": request_id_var.get()})))

    def _record_report_ai(report, actor):
        steps = report.get("trace") or []
        draft = next((x for x in reversed(steps)
                      if x.get("step") == "draft_report"), {})
        citations = len((report.get("evidence") or {}).get("docs") or [])
        usage = llm.get_last_usage() if llm_fn is None else {}
        failed = draft.get("status") == "error"
        _record_ai("report_draft", actor, report.get("project_id"),
                   usage=usage,
                   status="error" if failed else "success",
                   error_type="model_error" if failed else None,
                   citation_count=citations,
                   answer_found=bool(citations),
                   metadata={"report_id": report.get("id"),
                             "trace_detail": draft.get("detail")})
        if failed:
            try:
                store.record_system_event(
                    "model_error", draft.get("detail") or "Model lỗi",
                    level="warning", component="ai", actor=actor,
                    project_id=report.get("project_id"),
                    metadata={"report_id": report.get("id")})
            except Exception:
                pass

    def principal(authorization: str | None) -> Principal:
        try:
            user = authenticate(authorization, secret,
                                previous_secret=previous_secret)
        except AuthError as exc:
            raise HTTPException(status_code=401, detail=str(exc),
                                headers={"WWW-Authenticate": "Bearer"})
        # Đăng xuất/thu hồi có hiệu lực ngay: JWT còn hạn nhưng phiên
        # phía máy chủ đã thu hồi/hết hạn thì vẫn bị chặn 401.
        session = store.get_session(user.session_id) if user.session_id else None
        if (session is None or session.get("revoked_at")
                or session.get("username") != user.user
                or str(session.get("expires_at") or "")
                <= datetime.now(timezone.utc).isoformat()):
            raise HTTPException(
                status_code=401,
                detail="Phiên đăng nhập đã hết hạn hoặc bị thu hồi; "
                       "đăng nhập lại.",
                headers={"WWW-Authenticate": "Bearer"})
        # Vai trò/project lấy từ quyền hiệu lực hiện tại phía máy
        # chủ (cấu hình nền + ghi đè quản trị runtime), không tin
        # hẳn nội dung JWT cũ: thu hồi quyền có hiệu lực ngay.
        account, _override, disabled = effective_account(user.user)
        if account is None:
            raise HTTPException(status_code=401,
                                detail="Tài khoản không còn tồn tại.",
                                headers={"WWW-Authenticate": "Bearer"})
        if disabled:
            store.revoke_user_sessions(user.user)
            raise HTTPException(
                status_code=401,
                detail="Tài khoản đã bị khóa; liên hệ quản trị.",
                headers={"WWW-Authenticate": "Bearer"})
        actor_var.set(account.username)
        return Principal(user=account.username, role=account.role,
                         projects=account.projects,
                         session_id=user.session_id,
                         access_expires_at=user.access_expires_at)

    def require_view(user: Principal, project_id: str):
        if not user.can_view(project_id):
            audit_system("access_denied", user.user,
                         f"project={project_id} role={user.role}",
                         project_id=project_id, result="blocked")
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
        if user.role not in ("pm", "admin"):
            audit_system("access_denied", user.user,
                         f"project={project_id} role={user.role} "
                         "action=manage", project_id=project_id,
                         result="blocked")
            raise HTTPException(
                status_code=403,
                detail="Chỉ PM/quản trị mới tạo/trình/duyệt/từ chối/"
                       "sửa/gửi; nhân viên và bên liên quan chỉ xem.")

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
        return {"status": "ok", "report_store": store.backend,
                "version": os.getenv("APP_VERSION", "Tuần 8"),
                "commit": (os.getenv("GIT_COMMIT_SHA")
                           or os.getenv("RAILWAY_GIT_COMMIT_SHA")
                           or "chưa ghi")[:12]}

    def issue_session(account, session_id: str | None = None) -> dict:
        """Tạo phiên mới (đăng nhập) hoặc xoay vòng mã làm mới."""
        refresh_token = new_refresh_token()
        refresh_hash = hash_refresh_token(refresh_token)
        expires_at = (datetime.now(timezone.utc) + timedelta(
            seconds=auth_config["refresh_ttl"])).isoformat()
        if session_id is None:
            session_id = uuid.uuid4().hex
            store.create_session(session_id, account.username,
                                 refresh_hash, expires_at)
        access_token, access_exp = create_access_token(
            account, secret, session_id=session_id,
            ttl_seconds=auth_config["access_ttl"])
        return {
            "access_token": access_token, "token_type": "bearer",
            "expires_in": auth_config["access_ttl"],
            "expires_at": datetime.fromtimestamp(
                access_exp, tz=timezone.utc).isoformat(),
            "refresh_token": refresh_token,
            "refresh_expires_at": expires_at,
            "user": account.public(),
        }

    @app.get("/auth/config")
    def auth_config_public():
        # Chỉ chế độ demo local mới hiện tài khoản demo để demo lớp;
        # staging đặt AUTH_USERS_JSON/JWT_SECRET thì danh sách rỗng.
        sso = {"sso_enabled": oidc_config is not None,
               "mfa_supported": True}
        if not auth_config["demo_mode"]:
            return {"demo_mode": False, "demo_accounts": [], **sso}
        return {"demo_mode": True, **sso, "demo_accounts": [
            {"username": name, "password": info["password"],
             "role": info["role"], "projects": info["projects"]}
            for name, info in DEMO_USERS.items()]}

    @app.post("/auth/login")
    def login(req: LoginRequest, request: Request):
        client_ip = request.client.host if request.client else "unknown"
        attempt_key = f"{req.username}|{client_ip}"
        locked_until = store.login_lock_until(attempt_key)
        now_iso = datetime.now(timezone.utc).isoformat()
        if locked_until and locked_until > now_iso:
            audit_system("login_locked", req.username,
                         "đăng nhập khi đang khóa tạm", result="blocked",
                         target_type="user", target_id=req.username)
            raise HTTPException(
                status_code=429,
                detail="Đăng nhập sai quá nhiều lần; tài khoản bị khóa "
                       f"tạm thời đến {locked_until}.",
                headers={"Retry-After": str(auth_config["lock_seconds"])})
        account = check_credentials(effective_accounts(), req.username, req.password)
        if account is None:
            locked = store.record_login_failure(
                attempt_key, max_failed=auth_config["max_failed"],
                lock_seconds=auth_config["lock_seconds"])
            audit_system("login_failed", req.username,
                         "sai tên đăng nhập hoặc mật khẩu",
                         result="blocked", target_type="user",
                         target_id=req.username)
            if locked and locked > now_iso:
                raise HTTPException(
                    status_code=429,
                    detail="Đăng nhập sai quá nhiều lần; tài khoản bị "
                           f"khóa tạm thời đến {locked}.",
                    headers={"Retry-After": str(auth_config["lock_seconds"])})
            raise HTTPException(
                status_code=401,
                detail="Tên đăng nhập hoặc mật khẩu không đúng.")
        _eff, _ov, disabled = effective_account(account.username)
        if disabled:
            audit_system("login_blocked_locked", account.username,
                         "tài khoản đã bị quản trị khóa",
                         result="blocked", target_type="user",
                         target_id=account.username)
            raise HTTPException(
                status_code=403,
                detail="Tài khoản đã bị khóa; liên hệ quản trị.")
        # Patch 11: tài khoản bật MFA phải có mã TOTP đúng, chưa dùng.
        if account.mfa_secret:
            counter = verify_totp_counter(
                account.mfa_secret, req.mfa_code or "",
                last_used_counter=store.mfa_last_counter(account.username))
            if counter is None:
                store.record_login_failure(
                    attempt_key, max_failed=auth_config["max_failed"],
                    lock_seconds=auth_config["lock_seconds"])
                audit_system("login_mfa_failed", account.username,
                             "thiếu hoặc sai mã xác thực hai lớp",
                             result="blocked", target_type="user",
                             target_id=account.username)
                raise HTTPException(
                    status_code=401,
                    detail="Cần mã xác thực hai lớp 6 số đúng từ "
                           "ứng dụng xác thực.")
            store.save_mfa_counter(account.username, counter)
        store.reset_login_failures(attempt_key)
        actor_var.set(account.username)
        audit_system("login_success", account.username,
                     f"role={account.role} projects="
                     f"{','.join(account.projects)}",
                     target_type="user", target_id=account.username)
        return issue_session(account)


    @app.get("/auth/sso/login")
    def sso_login():
        """Patch 11: bắt đầu đăng nhập một lần OIDC (PKCE + state ký)."""
        if oidc_config is None:
            raise HTTPException(status_code=404,
                                detail="Đăng nhập một lần chưa được cấu hình.")
        state, nonce = create_oidc_state(secret)
        verifier, challenge = generate_pkce_pair()
        app.state.oidc_flows[state] = {
            "verifier": verifier, "nonce": nonce,
            "expires_at": time.time() + 600}
        return {"authorization_url": build_authorization_url(
            oidc_config, state=state, nonce=nonce,
            code_challenge=challenge)}

    @app.post("/auth/sso/callback")
    def sso_callback(req: dict):
        """Đổi mã ủy quyền lấy claims userinfo rồi cấp phiên nội bộ.

        Quyền vai trò/project lấy từ tài khoản nội bộ đã cấp; người
        lạ từ nhà cung cấp danh tính không tự thành tài khoản.
        """
        if oidc_config is None:
            raise HTTPException(status_code=404,
                                detail="Đăng nhập một lần chưa được cấu hình.")
        code = str(req.get("code") or "")
        state = str(req.get("state") or "")
        flow = app.state.oidc_flows.pop(state, None)
        try:
            verify_oidc_state(state, secret)
        except MfaSsoError as exc:
            raise HTTPException(status_code=401, detail=str(exc))
        if not code or flow is None or flow["expires_at"] < time.time():
            raise HTTPException(status_code=401,
                                detail="Luồng đăng nhập một lần đã hết hạn; thử lại.")
        try:
            if oidc_exchange is not None:
                claims = oidc_exchange(code, flow["verifier"], flow["nonce"])
            else:
                import httpx
                token_resp = httpx.post(
                    oidc_config.resolved_token_endpoint, timeout=15, data={
                        "grant_type": "authorization_code", "code": code,
                        "redirect_uri": oidc_config.redirect_uri,
                        "client_id": oidc_config.client_id,
                        "client_secret": oidc_config.client_secret,
                        "code_verifier": flow["verifier"]})
                token_resp.raise_for_status()
                access = token_resp.json().get("access_token")
                info_resp = httpx.get(
                    oidc_config.resolved_userinfo_endpoint, timeout=15,
                    headers={"Authorization": f"Bearer {access}"})
                info_resp.raise_for_status()
                claims = info_resp.json()
        except Exception:
            audit_system("sso_login_failed", "sso",
                         "đổi mã ủy quyền hoặc đọc userinfo thất bại",
                         result="blocked", target_type="user")
            raise HTTPException(status_code=401,
                                detail="Đăng nhập một lần thất bại; thử lại.")
        # Ánh xạ subject/email đã đăng ký trước, hoặc tên đăng nhập khớp.
        subject_values = {str(claims.get(k) or "").strip().lower()
                          for k in ("sub", "email", "preferred_username")}
        username = next(
            (name for name, acc in accounts.items()
             if subject_values & set(acc.sso_subjects)), None)
        if username is None:
            username = username_from_claims(
                claims, allowed_usernames=list(accounts),
                username_claims=oidc_config.username_claims)
        account, _ov, disabled = (effective_account(username)
                                  if username else (None, None, False))
        if account is None or disabled:
            audit_system("sso_login_blocked", username or "unknown",
                         "tài khoản nội bộ không tồn tại hoặc đã khóa",
                         result="blocked", target_type="user",
                         target_id=username)
            raise HTTPException(
                status_code=403,
                detail="Tài khoản chưa được cấp quyền trong hệ thống; "
                       "liên hệ quản trị.")
        actor_var.set(account.username)
        audit_system("sso_login_success", account.username,
                     f"role={account.role} projects="
                     f"{','.join(account.projects)}",
                     target_type="user", target_id=account.username)
        return issue_session(account)

    @app.post("/auth/refresh")
    def refresh_session(req: RefreshRequest):
        refresh_hash = hash_refresh_token(req.refresh_token)
        session = store.find_session_by_refresh_hash(refresh_hash)
        now_iso = datetime.now(timezone.utc).isoformat()
        if session is None or session.get("revoked_at"):
            raise HTTPException(status_code=401,
                                detail="Mã làm mới không hợp lệ.")
        if session.get("prev_refresh_hash") == refresh_hash:
            # Dùng lại mã làm mới cũ sau xoay vòng: dấu hiệu mã bị
            # đánh cắp, thu hồi cả phiên ngay.
            store.revoke_session(session["id"])
            audit_system("refresh_reuse_blocked", session["username"],
                         "dùng lại mã làm mới cũ; đã thu hồi phiên",
                         result="blocked", target_type="session",
                         target_id=session["id"])
            raise HTTPException(
                status_code=401,
                detail="Mã làm mới cũ đã bị dùng lại; phiên đã bị "
                       "thu hồi, đăng nhập lại.")
        if str(session.get("expires_at") or "") <= now_iso:
            raise HTTPException(status_code=401,
                                detail="Phiên đăng nhập đã hết hạn; "
                                       "đăng nhập lại.")
        account, _ov, disabled = effective_account(session["username"])
        if account is None or disabled:
            store.revoke_session(session["id"])
            raise HTTPException(status_code=401,
                                detail="Tài khoản không còn tồn tại "
                                       "hoặc đã bị khóa.")
        new_token = new_refresh_token()
        expires_at = (datetime.now(timezone.utc) + timedelta(
            seconds=auth_config["refresh_ttl"])).isoformat()
        if not store.rotate_session(
                session["id"], refresh_hash,
                hash_refresh_token(new_token), expires_at):
            raise HTTPException(status_code=401,
                                detail="Mã làm mới không hợp lệ.")
        access_token, access_exp = create_access_token(
            account, secret, session_id=session["id"],
            ttl_seconds=auth_config["access_ttl"])
        return {
            "access_token": access_token, "token_type": "bearer",
            "expires_in": auth_config["access_ttl"],
            "expires_at": datetime.fromtimestamp(
                access_exp, tz=timezone.utc).isoformat(),
            "refresh_token": new_token,
            "refresh_expires_at": expires_at,
            "user": account.public(),
        }

    @app.post("/auth/logout")
    def logout(authorization: str | None = Header(default=None)):
        user = principal(authorization)
        store.revoke_session(user.session_id)
        audit_system("logout", user.user, "đăng xuất một phiên",
                     target_type="session", target_id=user.session_id)
        return {"ok": True, "detail": "Đã đăng xuất; phiên đã bị thu hồi."}

    @app.post("/auth/logout-all")
    def logout_all(authorization: str | None = Header(default=None)):
        user = principal(authorization)
        revoked = store.revoke_user_sessions(user.user)
        audit_system("logout_all", user.user,
                     f"thu hồi {revoked} phiên",
                     target_type="user", target_id=user.user)
        return {"ok": True, "revoked_sessions": revoked,
                "detail": "Đã đăng xuất mọi thiết bị."}

    @app.get("/auth/sessions")
    def sessions(authorization: str | None = Header(default=None)):
        user = principal(authorization)
        now_iso = datetime.now(timezone.utc).isoformat()
        return {"sessions": [
            {**{k: row.get(k) for k in (
                "id", "created_at", "expires_at", "last_used_at")},
             "current": row["id"] == user.session_id}
            for row in store.list_sessions(user.user)
            if str(row.get("expires_at") or "") > now_iso]}

    @app.delete("/auth/sessions/{session_id}")
    def revoke_one_session(session_id: str,
                           authorization: str | None = Header(default=None)):
        user = principal(authorization)
        session = store.get_session(session_id)
        if session is None or (session["username"] != user.user
                               and not user.is_admin):
            raise HTTPException(status_code=404,
                                detail="Không tìm thấy phiên.")
        store.revoke_session(session_id)
        audit_system("session_revoked", user.user,
                     f"thu hồi phiên của {session['username']}",
                     target_type="session", target_id=session_id)
        return {"ok": True, "detail": "Đã thu hồi phiên."}

    @app.get("/me")
    def me(authorization: str | None = Header(default=None)):
        user = principal(authorization)
        session = store.get_session(user.session_id)
        access_expires_at = (
            datetime.fromtimestamp(user.access_expires_at,
                                   tz=timezone.utc).isoformat()
            if user.access_expires_at else None)
        remaining = max(0, int(user.access_expires_at
                               - datetime.now(timezone.utc).timestamp())) \
            if user.access_expires_at else 0
        return {"user": user.user, "role": user.role,
                "projects": list(user.projects),
                "session_id": user.session_id,
                "access_expires_at": access_expires_at,
                "access_expires_in_seconds": remaining,
                "session_expires_at": session.get("expires_at")
                if session else None}

    PERMISSION_MATRIX = [
        {"permission": "Tạo / trình / sửa / gửi báo cáo",
         "pm": "Có (project mình)", "viewer": "—",
         "stakeholder": "—", "admin": "Có"},
        {"permission": "Duyệt / từ chối",
         "pm": "Có, trừ bản mình tạo", "viewer": "—",
         "stakeholder": "—", "admin": "Có, trừ bản mình tạo"},
        {"permission": "Xem báo cáo", "pm": "Mọi trạng thái",
         "viewer": "Mọi trạng thái", "stakeholder": "Chỉ bản đã gửi",
         "admin": "Mọi trạng thái"},
        {"permission": "Bình luận", "pm": "Có", "viewer": "Có",
         "stakeholder": "Chỉ bản đã gửi", "admin": "Có"},
        {"permission": "Hỏi tài liệu có trích dẫn", "pm": "Có",
         "viewer": "Có", "stakeholder": "—", "admin": "Có"},
        {"permission": "Xuất Excel danh sách", "pm": "Có (theo quyền)",
         "viewer": "Có (theo quyền)",
         "stakeholder": "Chỉ bản đã gửi", "admin": "Có"},
        {"permission": "Xem nhật ký hệ thống",
         "pm": "Project mình + việc của mình", "viewer": "—",
         "stakeholder": "—", "admin": "Toàn hệ thống"},
        {"permission": "Quản trị người dùng / triển khai", "pm": "—",
         "viewer": "—", "stakeholder": "—", "admin": "Có"},
    ]

    def require_admin(user: Principal):
        if not user.is_admin:
            audit_system("access_denied", user.user,
                         f"role={user.role} action=admin",
                         result="blocked")
            raise HTTPException(
                status_code=403,
                detail="Chỉ quản trị mới thực hiện thao tác này.")

    def user_public_admin(username: str) -> dict:
        base = accounts[username]
        account, override, disabled = effective_account(username)
        now_iso = datetime.now(timezone.utc).isoformat()
        sessions = [row for row in store.list_all_sessions(username)
                    if not row.get("revoked_at")
                    and str(row.get("expires_at") or "") > now_iso]
        return {
            "user": username, "role": account.role,
            "projects": list(account.projects),
            "base_role": base.role, "base_projects": list(base.projects),
            "disabled": disabled,
            "status": "locked" if disabled else "active",
            "source": "runtime" if override else "config",
            "override_reason": override.get("reason") if override else None,
            "override_by": override.get("updated_by") if override else None,
            "override_at": override.get("updated_at") if override else None,
            "active_sessions": len(sessions),
            "sessions": [{k: row.get(k) for k in (
                "id", "created_at", "expires_at", "last_used_at")}
                for row in sessions],
        }

    @app.get("/users")
    def list_users(authorization: str | None = Header(default=None)):
        user = principal(authorization)
        require_admin(user)
        return {"users": [user_public_admin(name) for name in accounts],
                "permission_matrix": PERMISSION_MATRIX,
                "config_source": ("demo local" if auth_config["demo_mode"]
                                  else "AUTH_USERS_JSON"),
                "note": "Cấu hình nền giữ mật khẩu/quyền gốc; thay đổi "
                        "của quản trị lưu kho và áp dụng ngay."}

    def _guard_admin_change(actor: Principal, username: str,
                            new_role: str, new_disabled: bool):
        if username == actor.user and (new_disabled
                                       or new_role != "admin"):
            raise HTTPException(
                status_code=409,
                detail="Không tự khóa hoặc tự hạ quyền quản trị của "
                       "chính mình; nhờ quản trị khác thực hiện.")
        # Không để hệ thống mất quản trị đang hoạt động cuối cùng.
        active_admins = []
        for name in accounts:
            acc, _ov, dis = effective_account(name)
            if acc.role == "admin" and not dis:
                active_admins.append(name)
        if (username in active_admins and len(active_admins) == 1
                and (new_disabled or new_role != "admin")):
            raise HTTPException(
                status_code=409,
                detail="Đây là quản trị đang hoạt động cuối cùng; "
                       "cấp quản trị cho người khác trước.")

    @app.put("/users/{username}/access")
    def update_user_access(username: str, req: UserAccessRequest,
                           authorization: str | None = Header(default=None)):
        """Cấp/thu hồi vai trò+project kèm lý do; áp dụng ngay."""
        user = principal(authorization)
        require_admin(user)
        if username not in accounts:
            raise HTTPException(status_code=404,
                                detail="Không tìm thấy tài khoản.")
        projects = list(req.projects)
        if req.role == "admin" and not projects:
            projects = list(PROJECTS)
        _guard_admin_change(user, username, req.role, req.disabled)
        before, _ov, before_disabled = effective_account(username)
        store.save_user_override(
            username, role=req.role, projects=projects,
            disabled=req.disabled, reason=req.reason,
            updated_by=user.user)
        revoked = (store.revoke_user_sessions(username)
                   if req.disabled else 0)
        audit_system(
            "user_locked" if req.disabled and not before_disabled else
            "user_access_changed", user.user,
            f"{username}: {before.role}/{','.join(before.projects)}"
            f" -> {req.role}/{','.join(projects)}"
            f"{' (khóa, thu hồi ' + str(revoked) + ' phiên)' if req.disabled else ''}"
            f"; lý do: {req.reason}",
            target_type="user", target_id=username)
        return {"ok": True, "user": user_public_admin(username),
                "revoked_sessions": revoked,
                "detail": "Đã áp dụng quyền mới ngay; JWT cũ không "
                          "giữ quyền cũ vì máy chủ kiểm quyền hiệu lực."}

    @app.post("/users/{username}/lock")
    def lock_user(username: str, req: UserLockRequest,
                  authorization: str | None = Header(default=None)):
        user = principal(authorization)
        require_admin(user)
        if username not in accounts:
            raise HTTPException(status_code=404,
                                detail="Không tìm thấy tài khoản.")
        account, _ov, _dis = effective_account(username)
        _guard_admin_change(user, username, account.role, req.disabled)
        store.save_user_override(
            username, role=account.role, projects=list(account.projects),
            disabled=req.disabled, reason=req.reason,
            updated_by=user.user)
        revoked = (store.revoke_user_sessions(username)
                   if req.disabled else 0)
        audit_system("user_locked" if req.disabled else "user_unlocked",
                     user.user,
                     f"{username}; thu hồi {revoked} phiên; "
                     f"lý do: {req.reason}",
                     target_type="user", target_id=username)
        return {"ok": True, "user": user_public_admin(username),
                "revoked_sessions": revoked}

    @app.post("/users/{username}/reset-access")
    def reset_user_access(username: str, req: ConfirmActionRequest,
                          authorization: str | None = Header(default=None)):
        """Xóa ghi đè runtime, quay về quyền trong cấu hình nền."""
        user = principal(authorization)
        require_admin(user)
        if username not in accounts:
            raise HTTPException(status_code=404,
                                detail="Không tìm thấy tài khoản.")
        if not req.confirm:
            raise HTTPException(status_code=409,
                                detail="Chưa xác nhận đặt lại quyền.")
        base = accounts[username]
        _guard_admin_change(user, username, base.role, False)
        cleared = store.clear_user_override(username)
        audit_system("user_access_reset", user.user,
                     f"{username} về cấu hình nền "
                     f"{base.role}/{','.join(base.projects)}; "
                     f"lý do: {req.reason}",
                     target_type="user", target_id=username)
        return {"ok": True, "cleared": cleared,
                "user": user_public_admin(username)}

    @app.get("/users/permission-matrix.xlsx")
    def export_permission_matrix(
            authorization: str | None = Header(default=None)):
        user = principal(authorization)
        require_admin(user)
        rows = [["Quyền", "PM", "Nhân viên", "Bên liên quan", "Quản trị"]]
        rows += [[m["permission"], m["pm"], m["viewer"],
                  m["stakeholder"], m["admin"]]
                 for m in PERMISSION_MATRIX]
        rows.append([])
        rows.append(["Tài khoản", "Vai trò hiệu lực", "Project",
                     "Trạng thái", "Nguồn quyền", "Phiên đang hoạt động"])
        for name in accounts:
            info = user_public_admin(name)
            rows.append([name, info["role"], ", ".join(info["projects"]),
                         "Đã khóa" if info["disabled"] else "Đang hoạt động",
                         info["source"], info["active_sessions"]])
        audit_system("permission_matrix_exported", user.user,
                     "xuất ma trận quyền Excel", target_type="export",
                     target_id="permission-matrix")
        return Response(
            content=rows_to_xlsx(rows),
            media_type=("application/vnd.openxmlformats-officedocument."
                        "spreadsheetml.sheet"),
            headers={"Content-Disposition":
                     'attachment; filename="ma-tran-quyen.xlsx"'})


    # --- Patch 07: nhật ký nghiệp vụ toàn hệ thống ---
    def _audit_filters(user, *, actor, action, project_id, result, q,
                       created_from, created_to):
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
            bound_day = parsed + timedelta(days=1) if end else parsed
            return datetime(bound_day.year, bound_day.month, bound_day.day,
                            tzinfo=ZoneInfo("Asia/Ho_Chi_Minh")).isoformat()
        if result and result not in ("success", "blocked", "failed"):
            raise HTTPException(status_code=422,
                                detail="Kết quả lọc không hợp lệ.")
        scoped_project = project_id
        visible_projects = None
        if not user.is_admin:
            visible_projects = list(user.projects)
            if project_id and project_id not in user.projects:
                scoped_project = "__ngoai_quyen__"
        return {
            "actor": actor, "action": action,
            "project_id": scoped_project, "result": result, "q": q,
            "created_from": bound(created_from),
            "created_to": bound(created_to, end=True),
            "visible_projects": visible_projects,
            "visible_actor": user.user if visible_projects is not None else None,
        }

    def _require_audit_reader(user: Principal):
        if user.role not in ("pm", "admin"):
            audit_system("access_denied", user.user,
                         f"role={user.role} action=audit_log",
                         result="blocked")
            raise HTTPException(
                status_code=403,
                detail="Nhật ký hệ thống chỉ PM (project mình) và "
                       "quản trị (toàn hệ thống) xem được.")

    @app.get("/audit-logs")
    def audit_logs(actor: str | None = Query(default=None, max_length=64),
                   action: str | None = Query(default=None, max_length=64),
                   project_id: str | None = Query(default=None, max_length=32),
                   result: str | None = Query(default=None, max_length=20),
                   q: str | None = Query(default=None, max_length=80),
                   created_from: str | None = Query(default=None, max_length=40),
                   created_to: str | None = Query(default=None, max_length=40),
                   page: int = Query(default=1, ge=1, le=100000),
                   page_size: int = Query(default=50, ge=1, le=100),
                   authorization: str | None = Header(default=None)):
        user = principal(authorization)
        _require_audit_reader(user)
        filters = _audit_filters(
            user, actor=actor, action=action, project_id=project_id,
            result=result, q=q, created_from=created_from,
            created_to=created_to)
        rows, total = store.query_audit(
            page=page, page_size=page_size, **filters)
        return {"entries": redact(rows), "total": total, "page": page,
                "page_size": page_size,
                "total_pages": (total + page_size - 1) // page_size
                if total else 0,
                "scope": "toàn hệ thống" if user.is_admin else
                "project của bạn + hành động của bạn"}

    @app.get("/audit-logs/export.xlsx")
    def export_audit_logs(
            actor: str | None = Query(default=None, max_length=64),
            action: str | None = Query(default=None, max_length=64),
            project_id: str | None = Query(default=None, max_length=32),
            result: str | None = Query(default=None, max_length=20),
            q: str | None = Query(default=None, max_length=80),
            created_from: str | None = Query(default=None, max_length=40),
            created_to: str | None = Query(default=None, max_length=40),
            authorization: str | None = Header(default=None)):
        user = principal(authorization)
        _require_audit_reader(user)
        filters = _audit_filters(
            user, actor=actor, action=action, project_id=project_id,
            result=result, q=q, created_from=created_from,
            created_to=created_to)
        rows, _total = store.query_audit(page=1, page_size=5000, **filters)
        table = [["Thời gian (UTC)", "Người", "Hành động", "Project",
                  "Kết quả", "Đối tượng", "Chi tiết", "Mã truy vết",
                  "IP", "Thiết bị/trình duyệt", "Thời gian xử lý (ms)",
                  "Lý do", "Trước", "Sau"]]
        for row in rows:
            table.append([row.get("at"), row.get("actor"),
                          row.get("action"), row.get("project_id"),
                          row.get("result"),
                          row.get("target_id") or row.get("report_id"),
                          row.get("detail"), row.get("request_id"),
                          (row.get("metadata") or {}).get("client_ip"),
                          (row.get("metadata") or {}).get("user_agent"),
                          (row.get("metadata") or {}).get("duration_ms"),
                          (row.get("metadata") or {}).get("reason"),
                          json.dumps(
                              (row.get("metadata") or {}).get("before"),
                              ensure_ascii=False),
                          json.dumps(
                              (row.get("metadata") or {}).get("after"),
                              ensure_ascii=False)])
        audit_system("audit_log_exported", user.user,
                     f"xuất {len(rows)} dòng nhật ký Excel",
                     target_type="export", target_id="audit-log")
        return Response(
            content=rows_to_xlsx(redact(table), "Nhật ký"),
            media_type=("application/vnd.openxmlformats-officedocument."
                        "spreadsheetml.sheet"),
            headers={"Content-Disposition":
                     'attachment; filename="nhat-ky-he-thong.xlsx"'})

    @app.get("/audit-logs/verify-chain")
    def verify_chain(authorization: str | None = Header(default=None)):
        """Patch 12: kiểm chuỗi băm nhật ký chỉ ghi thêm (quản trị)."""
        user = principal(authorization)
        require_admin(user)
        result = store.verify_audit_chain()
        audit_system("audit_chain_verified", user.user,
                     f"checked={result['checked']} ok={result['ok']}",
                     result="success" if result["ok"] else "failed",
                     target_type="audit_log")
        return result

    # --- Patch 08: triển khai, sao lưu, khôi phục thử, quay lại ---
    PIPELINE_STEPS = [
        ("lint", "Kiểm tra phong cách mã (ruff)"),
        ("test", "Kiểm thử tự động (pytest)"),
        ("eval", "Eval quy trình + bảo mật SEC"),
        ("secret_scan", "Quét bí mật trong mã"),
        ("dependency_scan", "Quét thư viện phụ thuộc"),
        ("build", "Đóng gói Docker image"),
        ("deploy", "Triển khai staging Railway"),
        ("health", "Kiểm tra sức khỏe sau triển khai"),
    ]

    def _current_deployment() -> dict:
        return {
            "version": os.getenv("APP_VERSION", "Tuần 8"),
            "commit": os.getenv("GIT_COMMIT_SHA")
            or os.getenv("RAILWAY_GIT_COMMIT_SHA") or "chưa ghi",
            "branch": os.getenv("GIT_BRANCH")
            or os.getenv("RAILWAY_GIT_BRANCH") or "chưa ghi",
            "deployed_at": os.getenv("DEPLOYED_AT") or None,
            "deployed_by": os.getenv("DEPLOYED_BY") or "chưa ghi",
            "environment": os.getenv("APP_ENV", "local"),
            "log_url": os.getenv("CI_LOG_URL") or "",
            "report_store": store.backend,
        }

    def _deployment_alerts(events: list[dict]) -> list[dict]:
        alerts = []
        deploys = [e for e in events if e["event_type"] == "deployment"]
        backups = [e for e in events if e["event_type"] == "backup"]
        if deploys and deploys[0]["status"] == "failed":
            alerts.append({
                "level": "error", "code": "pipeline_red",
                "message": "Lượt triển khai gần nhất thất bại (dây "
                           "chuyền đỏ); staging giữ bản cũ, xem log CI."})
        if not backups:
            alerts.append({
                "level": "warning", "code": "no_backup",
                "message": "Chưa có bản sao lưu nào được ghi; bấm Sao "
                           "lưu ngay và bật sao lưu tự động của nhà "
                           "cung cấp cơ sở dữ liệu."})
        elif backups[0]["status"] == "failed":
            alerts.append({
                "level": "error", "code": "backup_failed",
                "message": "Lượt sao lưu gần nhất thất bại; kiểm tra "
                           "kho và chạy sao lưu lại."})
        else:
            try:
                made = datetime.fromisoformat(
                    str(backups[0]["created_at"]).replace("Z", "+00:00"))
                if made.tzinfo is None:
                    made = made.replace(tzinfo=timezone.utc)
                if datetime.now(timezone.utc) - made > timedelta(days=7):
                    alerts.append({
                        "level": "warning", "code": "backup_stale",
                        "message": "Bản sao lưu gần nhất đã quá 7 ngày."})
            except (TypeError, ValueError):
                pass
        return alerts

    @app.get("/deployment")
    def deployment(authorization: str | None = Header(default=None)):
        user = principal(authorization)
        if user.role not in ("pm", "admin"):
            raise HTTPException(
                status_code=403,
                detail="Trang triển khai chỉ PM/quản trị xem được.")
        events = store.list_deployment_events(limit=50)
        latest = next((e for e in events
                       if e["event_type"] == "deployment"), None)
        recorded = {}
        if latest:
            for step in latest.get("steps") or []:
                if isinstance(step, dict) and step.get("key"):
                    recorded[step["key"]] = step
        steps = []
        for key, label in PIPELINE_STEPS:
            info = recorded.get(key) or {}
            steps.append({
                "key": key, "label": label,
                "status": info.get("status") or "not_recorded",
                "detail": info.get("detail") or
                "Chưa có kết quả ghi từ CI cho bước này.",
                "log_url": info.get("log_url") or
                (latest.get("log_url") if latest else "") or "",
            })
        successes = [e for e in events
                     if e["event_type"] == "deployment"
                     and e["status"] == "success"]
        current = _current_deployment()
        base_commit = current["commit"]
        if base_commit == "chưa ghi" and successes:
            base_commit = successes[0].get("commit_sha")
        previous = next(
            (e for e in successes
             if e.get("commit_sha") and
             e["commit_sha"] != base_commit), None)
        jira_health = None
        health_fn = getattr(jira_client, "health", None)
        if callable(health_fn):
            try:
                jira_health = bool(health_fn())
            except Exception:
                jira_health = False
        # Patch 14: giám sát/cảnh báo gộp chỉ số, nhật ký, triển khai.
        since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        monitoring = evaluate_health(
            metrics=app.state.metrics, deployment_events=events,
            audit_counts=store.audit_counts(
                since, projects=_monitoring_scope(user)[0],
                actor=_monitoring_scope(user)[1]),
            jira_health=jira_health)
        alerts = monitoring["alerts"]
        return redact({
            "current": current, "steps": steps, "events": events,
            "latest_deployment": latest, "previous_deployment": previous,
            "alerts": alerts,
            "health": {"api": "ok", "report_store": store.backend,
                       "jira_readonly": ("ok" if jira_health else
                                         "unavailable"
                                         if jira_health is False
                                         else "unknown"),
                       "checked_at": datetime.now(
                           ZoneInfo("Asia/Ho_Chi_Minh")).isoformat()},
            "can_admin": user.is_admin, "monitoring": monitoring,
            "note": "Kết quả từng bước lấy từ sự kiện CI/quản trị ghi "
                    "vào kho; chưa ghi thì hiện Chưa ghi, không tự "
                    "báo xanh.",
        })

    @app.post("/deployment/events", status_code=201)
    def record_deployment(
            req: DeploymentEventRequest,
            authorization: str | None = Header(default=None),
            x_deployment_token: str | None = Header(default=None)):
        """CI ghi kết quả triển khai bằng mã riêng, hoặc quản trị ghi tay."""
        expected = os.getenv("DEPLOYMENT_RECORD_TOKEN", "").strip()
        if len(expected) >= 16 and x_deployment_token and hmac.compare_digest(x_deployment_token, expected):
            actor = "ci"
        else:
            user = principal(authorization)
            require_admin(user)
            actor = user.user
        steps = []
        for step in req.steps:
            if isinstance(step, dict):
                steps.append({
                    "key": str(step.get("key", ""))[:40],
                    "status": str(step.get("status", ""))[:20],
                    "detail": redact(str(step.get("detail", ""))[:300]),
                    "log_url": str(step.get("log_url", ""))[:500]})
        event = store.record_deployment_event(
            event_type="deployment", actor=actor, status=req.status,
            environment=req.environment, version=req.version,
            commit_sha=req.commit_sha, branch=req.branch,
            detail=req.detail, log_url=req.log_url, steps=steps)
        audit_system("deployment_recorded", actor,
                     f"{req.environment} {req.version} "
                     f"commit={req.commit_sha[:12]} {req.status}",
                     result="success" if req.status == "success"
                     else "failed" if req.status == "failed" else "success",
                     target_type="deployment",
                     target_id=str(event["id"]))
        return JSONResponse(status_code=201, content=redact(event))

    @app.post("/deployment/backup")
    def backup_now(authorization: str | None = Header(default=None)):
        """Sao lưu logic ngay; trả file JSON để tải về lưu ngoài hệ thống."""
        user = principal(authorization)
        require_admin(user)
        started = time.monotonic()
        try:
            snapshot = redact(store.backup_snapshot())
        except Exception as exc:
            store.record_deployment_event(
                event_type="backup", actor=user.user, status="failed",
                detail=f"sao lưu lỗi: {type(exc).__name__}")
            audit_system("backup_failed", user.user, "sao lưu thất bại",
                         result="failed", target_type="backup")
            raise HTTPException(status_code=503,
                                detail="Sao lưu thất bại; xem nhật ký.")
        payload = json.dumps(snapshot, ensure_ascii=False, sort_keys=True)
        checksum = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        seconds = round(time.monotonic() - started, 3)
        event = store.record_deployment_event(
            event_type="backup", actor=user.user, status="success",
            version=_current_deployment()["version"],
            commit_sha=_current_deployment()["commit"],
            detail=f"counts={snapshot['counts']} sha256={checksum} "
                   f"thời gian {seconds}s; không chứa mật khẩu/băm "
                   "mã làm mới")
        audit_system("backup_created", user.user,
                     f"counts={snapshot['counts']} sha256={checksum[:16]}",
                     target_type="backup", target_id=str(event["id"]))
        return {"ok": True, "event": redact(event),
                "checksum_sha256": checksum, "duration_seconds": seconds,
                "counts": snapshot["counts"], "snapshot": snapshot}

    @app.post("/deployment/restore-test")
    def restore_test(req: RestoreTestRequest,
                     authorization: str | None = Header(default=None)):
        """Khôi phục thử vào kho tạm, đếm đối chiếu, không ghi đè kho thật."""
        user = principal(authorization)
        require_admin(user)
        if not req.confirm:
            raise HTTPException(
                status_code=409,
                detail="Chưa xác nhận khôi phục thử.")
        started = time.monotonic()
        snapshot = req.snapshot or redact(store.backup_snapshot())
        if snapshot.get("format") != "ai-delivery-backup-v1" or not isinstance(
                snapshot.get("tables"), dict):
            raise HTTPException(
                status_code=422,
                detail="File sao lưu sai khuôn ai-delivery-backup-v1.")
        tables = snapshot["tables"]
        restored = {}
        for name in ("reports", "audit_log", "report_comments",
                     "report_schedules", "user_overrides",
                     "deployment_events"):
            rows = tables.get(name) or []
            if not isinstance(rows, list):
                raise HTTPException(status_code=422,
                                    detail=f"Bảng {name} trong sao lưu hỏng.")
            restored[name] = len(rows)
        # Nạp thật báo cáo vào kho SQLite tạm để chứng minh đọc lại được.
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            probe = ReportStore(Path(tmp) / "restore-probe.db")
            for row in tables.get("reports") or []:
                report = dict(row)
                for field in ("draft", "evidence", "trace"):
                    if isinstance(report.get(field), str):
                        report[field] = json.loads(report[field])
                probe.save(report)
            _rows, total = probe.query_reports(
                list(PROJECTS), page=1, page_size=1)
        seconds = round(time.monotonic() - started, 3)
        ok = total == restored["reports"]
        event = store.record_deployment_event(
            event_type="restore_test", actor=user.user,
            status="success" if ok else "failed",
            detail=f"khôi phục thử vào kho tạm counts={restored} "
                   f"đọc lại báo cáo={total} thời gian {seconds}s; "
                   f"lý do: {req.reason}; kho đang chạy không bị ghi đè")
        audit_system("restore_tested", user.user,
                     f"counts={restored} thời gian {seconds}s",
                     result="success" if ok else "failed",
                     target_type="backup", target_id=str(event["id"]))
        return {"ok": ok, "event": redact(event), "restored": restored,
                "duration_seconds": seconds,
                "detail": "Đã khôi phục thử vào kho tạm và đọc lại; "
                          "kho đang chạy không bị ghi đè."}

    @app.post("/deployment/rollback")
    def rollback(req: ConfirmActionRequest,
                 authorization: str | None = Header(default=None)):
        """Yêu cầu quay lại bản cũ có xác nhận; không tự deploy thay người.

        Ứng dụng không giữ khóa Railway nên không tự triển khai lại:
        hệ thống ghi yêu cầu + bản đích + lệnh nguyên văn để quản trị
        thực hiện trên Railway/GitHub, tránh báo thành công giả.
        """
        user = principal(authorization)
        require_admin(user)
        if not req.confirm:
            raise HTTPException(
                status_code=409,
                detail="Chưa xác nhận quay lại bản cũ.")
        events = store.list_deployment_events(limit=50)
        current = _current_deployment()
        # Patch 15: kiểm xác nhận + chọn bản đích bằng module giám sát.
        plan = build_rollback_plan(
            confirm=req.confirm, reason=req.reason,
            deployment_events=events, current_commit=current["commit"],
            requested_by=user.user)
        target = plan.get("target")
        if target is None:
            raise HTTPException(
                status_code=409,
                detail="Chưa có bản triển khai thành công trước đó "
                       "được ghi để quay lại.")
        event = store.record_deployment_event(
            event_type="rollback", actor=user.user, status="running",
            version=target.get("version") or "",
            commit_sha=target["commit_sha"],
            branch=target.get("branch") or "",
            detail=f"yêu cầu quay lại bản {target.get('version')} "
                   f"commit {target['commit_sha'][:12]}; "
                   f"lý do: {req.reason}; chờ quản trị thực hiện "
                   "trên Railway/GitHub rồi kiểm tra /health")
        audit_system("rollback_requested", user.user,
                     f"về commit {target['commit_sha'][:12]}; "
                     f"lý do: {req.reason}",
                     target_type="deployment",
                     target_id=str(event["id"]))
        return {"ok": True, "event": redact(event), "target": redact(target),
                "status": "requested",
                "instructions": plan.get("instructions") or [],
                "detail": "Đã ghi yêu cầu quay lại bản cũ. Ứng dụng "
                          "không tự deploy thay quản trị."}

    @app.get("/monitoring")
    def monitoring(authorization: str | None = Header(default=None),
                   window_hours: int = Query(default=24, ge=1, le=720)):
        """Giám sát nâng cao: sức khỏe, AI, sự cố, độ trễ, cache."""
        user = principal(authorization)
        if user.role not in ("pm", "admin"):
            raise HTTPException(status_code=403,
                                detail="Giám sát chỉ PM/quản trị xem được.")
        cache_key = (user.user, user.role, tuple(user.projects), window_hours)
        cached = app.state.monitoring_cache.get(cache_key)
        if cached and time.monotonic() - cached[0] < 5:
            app.state.cache_stats["hits"] += 1
            payload = dict(cached[1])
            payload["advanced"] = dict(payload["advanced"])
            payload["advanced"]["cache"] = {
                **app.state.cache_stats, "entries": len(app.state.monitoring_cache),
                "hit_rate": round(app.state.cache_stats["hits"] / max(1, sum(app.state.cache_stats.values())), 4)}
            return redact(payload)
        app.state.cache_stats["misses"] += 1
        since = (datetime.now(timezone.utc) - timedelta(hours=window_hours)).isoformat()
        health_fn = getattr(jira_client, "health", None)
        jira_health = None
        if callable(health_fn):
            try:
                jira_health = bool(health_fn())
            except Exception:
                jira_health = False
        samples = sorted(app.state.metrics["latency_samples"])
        metrics = dict(app.state.metrics)
        metrics["p95_latency_ms"] = (samples[min(len(samples)-1, int(len(samples)*0.95))] if samples else None)
        result = evaluate_health(
            metrics=metrics,
            deployment_events=store.list_deployment_events(limit=50),
            audit_counts=store.audit_counts(
                since, projects=_monitoring_scope(user)[0],
                actor=_monitoring_scope(user)[1]),
            jira_health=jira_health)
        advanced = store.observability_summary(
            since, projects=_monitoring_scope(user)[0],
            actor=_monitoring_scope(user)[1])
        advanced["window_hours"] = window_hours
        advanced["features"] = _feature_latency()
        total_cache = sum(app.state.cache_stats.values())
        advanced["cache"] = {**app.state.cache_stats,
                             "entries": len(app.state.monitoring_cache),
                             "hit_rate": round(app.state.cache_stats["hits"]/total_cache, 4) if total_cache else 0}
        alerts = list(result.get("alerts") or [])
        ai = advanced["ai"]
        events = advanced["system_events"]
        if ai["calls"] >= 5 and ai["error_rate"] >= 0.2:
            alerts.append({
                "level": "error", "code": "ai_error_rate_high",
                "message": f"Tỉ lệ lỗi AI {ai['error_rate']:.0%} trong "
                           f"{window_hours} giờ; kiểm tra model/kết nối."})
        if ai["calls"] >= 5 and ai["no_citation_rate"] >= 0.5:
            alerts.append({
                "level": "warning", "code": "ai_no_citation_high",
                "message": "Tỉ lệ lượt AI không citation "
                           f"{ai['no_citation_rate']:.0%}; kiểm tra kho "
                           "tài liệu/câu hỏi."})
        if events["errors"]:
            alerts.append({
                "level": "error", "code": "system_errors",
                "message": f"Có {events['errors']} sự cố hệ thống mức "
                           f"error trong {window_hours} giờ; mở nhật ký "
                           "hệ thống theo mã truy vết."})
        if ai["p95_latency_ms"] and ai["p95_latency_ms"] >= 10000:
            alerts.append({
                "level": "warning", "code": "ai_latency_high",
                "message": f"Độ trễ AI p95 {ai['p95_latency_ms']:.0f} ms; "
                           "kiểm tra model và bằng chứng đầu vào."})
        result["alerts"] = alerts
        result["advanced"] = advanced
        app.state.monitoring_cache[cache_key] = (time.monotonic(), result)
        return redact(result)

    @app.get("/system-events")
    def system_events(level: str | None = Query(default=None, max_length=20),
                      q: str | None = Query(default=None, max_length=80),
                      limit: int = Query(default=50, ge=1, le=200),
                      authorization: str | None = Header(default=None)):
        user = principal(authorization)
        if user.role not in ("pm", "admin"):
            raise HTTPException(status_code=403, detail="Nhật ký hệ thống chỉ PM/quản trị xem được.")
        scope_projects, scope_actor = _monitoring_scope(user)
        entries = store.query_system_events(
            level=level, q=q, limit=limit,
            projects=scope_projects, actor=scope_actor)
        return {"entries": redact(entries)}

    @app.get("/metrics")
    def metrics(authorization: str | None = Header(default=None)):
        user = principal(authorization)
        if user.role not in ("pm", "admin"):
            raise HTTPException(status_code=403, detail="Chỉ số hệ thống chỉ PM/quản trị xem được.")
        m = app.state.metrics
        avg = round(m["total_latency_ms"] / m["requests"], 1) if m["requests"] else 0.0
        samples = sorted(m["latency_samples"])
        since = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        return {"requests": m["requests"], "avg_latency_ms": avg,
                "p95_latency_ms": samples[min(len(samples)-1, int(len(samples)*0.95))] if samples else None,
                "by_status": m["by_status"], "by_feature": _feature_latency(),
                "cache": app.state.cache_stats,
                "advanced": store.observability_summary(
                    since, projects=_monitoring_scope(user)[0],
                    actor=_monitoring_scope(user)[1]),
                "llm_last_usage": llm.get_last_usage()}

    @app.post("/reports", status_code=201)
    def create(req: CreateReportRequest,
               authorization: str | None = Header(default=None)):
        user = principal(authorization)
        require_pm(user, req.project_id)
        _rate_limit(user, "create_report", _env_int("RATE_LIMIT_CREATE_REPORT_PER_MINUTE", 20))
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
        _record_report_ai(report, user.user)
        return JSONResponse(status_code=201, content=public(report))

    def run_action(report_id, authorization, fn):
        user = principal(authorization)
        report = load_report(report_id)
        require_pm(user, report["project_id"])
        before = {"status": report["status"], "reviewer": report.get("reviewer"),
                  "revision": (report.get("draft") or {}).get("revision")}
        try:
            updated = fn(user)
            audit_system("report_state_changed", user.user,
                         f"project={report['project_id']} {before['status']} -> {updated['status']}",
                         project_id=report["project_id"], report_id=report_id,
                         before=before,
                         after={"status": updated["status"],
                                "reviewer": updated.get("reviewer"),
                                "revision": (updated.get("draft") or {}).get("revision")})
            return public(updated)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=redact(str(exc)))
        except NotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except ConflictError as exc:
            raise HTTPException(status_code=409, detail=redact(str(exc)))

    def report_summary(report: dict) -> dict:
        waiting_hours = None
        sla_overdue = False
        if report["status"] == "awaiting_review":
            try:
                submitted = report["draft"].get("submitted_at") or report.get("updated_at")
                updated = datetime.fromisoformat(
                    str(submitted).replace("Z", "+00:00"))
                if updated.tzinfo is None:
                    updated = updated.replace(tzinfo=timezone.utc)
                waiting_hours = max(0.0, round(
                    (datetime.now(timezone.utc) - updated).total_seconds() / 3600, 1))
                sla_overdue = waiting_hours >= 24
            except (TypeError, ValueError):
                pass
        return redact({
            "id": report["id"], "project_id": report["project_id"],
            "status": report["status"], "reviewer": report["reviewer"],
            "reject_reason": report["reject_reason"],
            "revision": report["draft"].get("revision", 0),
            "assignee": report["draft"].get("assignee"),
            # Người duyệt thật (đã duyệt/từ chối/gửi) thắng assignee;
            # assignee chỉ là người được gán khi còn chờ duyệt.
            "reviewer_display": (
                report["reviewer"]
                if report["status"] in ("approved", "rejected", "sent")
                and report.get("reviewer")
                else ("chưa rõ người duyệt"
                      if report["status"] in ("approved", "rejected", "sent")
                      else (f'{report["draft"].get("assignee")} (được gán)'
                            if report["draft"].get("assignee") else "chưa gán"))),
            "creator": report["draft"].get("created_by") or "chưa rõ",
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

    def _list_filters(user, *, status, q, assignee, reviewer, mine, sla_overdue,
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
            bound_day = parsed + timedelta(days=1) if end else parsed
            return datetime(bound_day.year, bound_day.month, bound_day.day,
                            tzinfo=ZoneInfo("Asia/Ho_Chi_Minh")).isoformat()
        cutoff = ((datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
                  if sla_overdue else None)
        return {
            "status": visible_query(user, status),
            "q": q.strip() if q else None,
            "assignee": assignee, "reviewer": reviewer,
            "queue_user": user.user if mine else None,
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
        default="newest",
        pattern="^(priority|waiting_longest|newest|oldest|updated_newest)$")


    @app.get("/overview")
    def overview(authorization: str | None = Header(default=None)):
        """Patch 04: tổng quan đếm đúng toàn kho theo quyền, không
        suy từ một trang danh sách. Bên liên quan chỉ thấy số đã gửi."""
        user = principal(authorization)
        projects = list(user.projects)
        now_vn = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))
        today_start = now_vn.replace(hour=0, minute=0, second=0,
                                     microsecond=0).isoformat()
        sla_cutoff = (datetime.now(timezone.utc)
                      - timedelta(hours=24)).isoformat()

        def total(**filters):
            _rows, count = store.query_reports(
                projects, page=1, page_size=1, **filters)
            return count

        if user.role == "stakeholder":
            counts = {"awaiting_review": 0, "sla_overdue": 0,
                      "with_blocker": 0, "my_queue": 0,
                      "sent": total(status="sent"),
                      "sent_today": total(status="sent",
                                          updated_from=today_start)}
            latest, _ = store.query_reports(
                projects, status="sent", sort="newest", page=1, page_size=5)
            tasks = []
        else:
            counts = {
                "awaiting_review": total(status="awaiting_review"),
                "sla_overdue": total(sla_overdue_before=sla_cutoff),
                "with_blocker": total(has_blocker=True),
                "my_queue": total(queue_user=user.user)
                if user.role in ("pm", "admin") else 0,
                "sent": total(status="sent"),
                "sent_today": total(status="sent",
                                    updated_from=today_start),
                "draft": total(status="draft"),
                "approved": total(status="approved"),
            }
            latest, _ = store.query_reports(
                projects, sort="newest", page=1, page_size=5)
            tasks = []
            seen = set()

            def add_tasks(rows, action):
                for row in rows:
                    if row["id"] in seen or len(tasks) >= 8:
                        continue
                    seen.add(row["id"])
                    summary = report_summary(row)
                    summary["action"] = action
                    tasks.append(summary)

            if user.role in ("pm", "admin"):
                queue_rows, _ = store.query_reports(
                    projects, queue_user=user.user,
                    sort="waiting_longest", page=1, page_size=5)
                add_tasks([r for r in queue_rows
                           if (r["draft"].get("created_by") != user.user)],
                          "Duyệt hoặc từ chối")
                approved_rows, _ = store.query_reports(
                    projects, status="approved", sort="newest",
                    page=1, page_size=3)
                add_tasks(approved_rows, "Gửi báo cáo đã duyệt")
            draft_rows, _ = store.query_reports(
                projects, status="draft", creator=user.user,
                sort="newest", page=1, page_size=3)
            add_tasks(draft_rows, "Hoàn thiện và trình duyệt")
            blocker_rows, _ = store.query_reports(
                projects, has_blocker=True, status="awaiting_review",
                sort="waiting_longest", page=1, page_size=3)
            add_tasks(blocker_rows, "Xử lý việc bị chặn")
        jira_health = None
        health_fn = getattr(jira_client, "health", None)
        if callable(health_fn):
            try:
                jira_health = bool(health_fn())
            except Exception:
                jira_health = False
        return redact({
            "counts": counts,
            "latest": [report_summary(r) for r in latest],
            "today_tasks": tasks,
            "health": {
                "api": "ok", "report_store": store.backend,
                "jira_readonly": ("ok" if jira_health else
                                  "unavailable" if jira_health is False
                                  else "unknown"),
                "checked_at": now_vn.isoformat(),
            },
            "user": user.user, "role": user.role, "projects": projects,
        })

    @app.get("/reports")
    def list_reports(
            status: str | None = _STATUS_Q,
            q: str | None = Query(default=None, max_length=80),
            assignee: str | None = Query(default=None, max_length=64),
            reviewer: str | None = Query(default=None, max_length=64),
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
            user, status=status, q=q, assignee=assignee,
            reviewer=reviewer, mine=mine,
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
            reviewer: str | None = Query(default=None, max_length=64),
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
                user, status=status, q=q, assignee=assignee,
            reviewer=reviewer, mine=mine,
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
        audit_system("reports_exported", user.user,
                     f"xuất Excel {len(reports)} báo cáo theo bộ lọc",
                     project_id=project_id, target_type="export",
                     target_id="reports")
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
        if user.role not in ("pm", "admin"):
            raise HTTPException(status_code=403,
                                detail="Chỉ PM/quản trị mới duyệt hàng loạt.")
        allowed_ids = []
        results = []
        unique_ids = list(dict.fromkeys(req.report_ids))
        for report_id in unique_ids:
            report = store.get(report_id)
            if report is None or not user.can_manage(report["project_id"]):
                results.append({"id": report_id, "ok": False, "status": None,
                                "error": "Không có quyền hoặc không tìm thấy."})
            else:
                allowed_ids.append(report_id)
        results.extend(bulk_approve_reports(store, allowed_ids, user.user))
        audit_system("bulk_approve", user.user,
                     f"duyệt hàng loạt {len(unique_ids)} bản: "
                     f"{', '.join(unique_ids)}",
                     target_type="report",
                     target_id=",".join(unique_ids)[:200])
        order = {report_id: i for i, report_id in enumerate(unique_ids)}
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
        audit_system("schedule_saved", user.user,
                     f"project={req.project_id} enabled={req.enabled} "
                     f"weekday={req.weekday} time={req.time}",
                     project_id=req.project_id, target_type="schedule",
                     target_id=req.project_id)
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
        now = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))
        claimed = store.claim_due_schedule(
            project_id, now.isoformat(),
            next_schedule_run(schedule["weekday"], schedule["time_text"], now))
        if claimed is None:
            return {"created": False, "reason": "Chưa đến hạn hoặc lượt đã được chạy.",
                    "next_run_at": schedule["next_run_at"]}
        try:
            report = create_report(
                store, project_id=project_id, allowed_project=project_id,
                today=date.today(), sprint_id=schedule["sprint_id"],
                jira=jira_client, llm_fn=draft_fn,
                manifest_path=manifest_path,
                actor=f"schedule:{user.user}",
                usage_fn=llm.get_last_usage if llm_fn is None else None)
            # Patch 05: lịch chỉ tạo bản chờ duyệt, không tự gửi.
            _record_report_ai(report, f"schedule:{user.user}")
            report = submit_report(store, report["id"],
                                   f"schedule:{user.user}")
        except Exception as exc:
            schedule_now = store.record_schedule_result(
                project_id, "error", error=str(exc))
            return {"created": False,
                    "reason": "Lượt lịch lỗi: " + redact(str(exc)),
                    "schedule": schedule_now,
                    "next_run_at": claimed["next_run_at"]}
        store.audit(report["id"], "scheduled_created", user.user,
                    f"project={project_id} status=awaiting_review")
        schedule_now = store.record_schedule_result(
            project_id, "created_awaiting_review", report_id=report["id"])
        return {"created": True, "report": public(report),
                "schedule": schedule_now,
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
        require_pm(user, report["project_id"])
        try:
            return check_report_freshness(
                store, report_id, user.user, jira=jira_client,
                manifest_path=manifest_path)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=redact(str(exc)))

    @app.post("/reports/{report_id}/refresh")
    def refresh_report_endpoint(report_id: str,
                authorization: str | None = Header(default=None)):
        """PM tạo lại nội dung draft/rejected từ dữ kiện mới."""
        user = principal(authorization)
        report = load_report(report_id)
        require_pm(user, report["project_id"])
        try:
            refreshed = refresh_report(
                store, report_id, user.user, jira=jira_client,
                llm_fn=draft_fn, manifest_path=manifest_path,
                usage_fn=llm.get_last_usage if llm_fn is None else None)
            _record_report_ai(refreshed, user.user)
            return public(refreshed)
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
        known_pms = {name for name, account in effective_accounts().items()
                     if account.role in ("pm", "admin")
                     and not effective_account(name)[2]
                     and account.principal().can_view(report["project_id"])}
        if req.assignee not in known_pms:
            raise HTTPException(
                status_code=422,
                detail=f"Không có PM {req.assignee} cho project "
                       f"{report['project_id']}; kiểm tra tên đăng nhập.")
        if req.assignee == (report.get("draft") or {}).get("created_by"):
            raise HTTPException(
                status_code=422,
                detail="Không gán người tạo làm người duyệt báo cáo "
                       "của chính họ; chọn PM khác.")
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
        if is_secret_request(req.body) or redact(req.body) != req.body:
            audit_system("comment_blocked_secret", user.user,
                         "bình luận chứa bí mật/dữ liệu cá nhân bị chặn",
                         project_id=report["project_id"],
                         result="blocked", report_id=report_id)
            raise HTTPException(
                status_code=403,
                detail="Không ghi bí mật hoặc dữ liệu cá nhân vào "
                       "bình luận; bình luận bị chặn và không được lưu.")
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
        status_labels = {"draft": "Bản nháp",
                         "awaiting_review": "Chờ PM duyệt",
                         "approved": "Đã duyệt", "rejected": "Đã từ chối",
                         "sent": "Đã gửi"}
        status_label = status_labels.get(report["status"], report["status"])
        reviewer_label = report.get("reviewer") or (
            "chưa rõ người duyệt" if report["status"] in ("approved", "sent")
            else "chưa duyệt")
        sprint_label = (report.get("evidence") or {}).get("sprint_id", "")
        citations = ", ".join(
            str(d.get("document_id"))
            for d in (report.get("evidence") or {}).get("docs", []))
        missing_items = "; ".join(
            str(m) for m in (report.get("evidence") or {}).get("missing", []))
        page = f"""<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8">
<title>Báo cáo {html_lib.escape(report_id)}</title>
<style>body{{font-family:Arial,sans-serif;max-width:800px;margin:32px auto;
line-height:1.55;color:#1d2a36}}h1{{color:#102f4c}}h2{{color:#102f4c;
border-bottom:2px solid #b9c6d4;padding-bottom:4px}}@media print{{
button{{display:none}}body{{margin:12mm}}}}</style></head><body>
<button onclick="window.print()">In / Lưu thành PDF</button>
<h1>Báo cáo tuần {html_lib.escape(report['project_id'])}</h1>
<p>Mã: {html_lib.escape(report_id)} · Project:
{html_lib.escape(report['project_id'])} · Sprint:
{html_lib.escape(str(sprint_label))} · Trạng thái:
{html_lib.escape(status_label)} · Người duyệt:
{html_lib.escape(str(reviewer_label))}</p>
{body}<hr><p>Nguồn tài liệu: {html_lib.escape(citations or "không có")}</p>
<p>Thiếu bằng chứng: {html_lib.escape(missing_items or "không có")}</p>
<p>Audit: {html_lib.escape(', '.join(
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
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=redact(str(exc)))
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
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=redact(str(exc)))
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
        """Patch 06 F01: hỏi tài liệu đúng project, citation từng dòng.

        Lọc quyền nằm trong truy vấn nguồn (SQL pgvector WHERE
        project_id trước ORDER BY/LIMIT; manifest chỉ đọc mục đúng
        project) và kiểm lại project từng tài liệu trước khi xếp
        hạng. Không nguồn khớp thì từ chối rõ, không đoán. Lệnh độc
        trong câu hỏi/tài liệu bị coi là dữ kiện và loại/chặn bằng
        code; bí mật/dữ liệu cá nhân bị che trước khi trả.
        """
        import unicodedata

        ask_started = time.monotonic()
        user = principal(authorization)
        require_view(user, req.project_id)
        _rate_limit(user, "ask_document", _env_int("RATE_LIMIT_ASK_PER_MINUTE", 30))
        if user.role == "stakeholder":
            audit_system("ask_blocked", user.user,
                         f"project={req.project_id} stakeholder hỏi tài liệu",
                         project_id=req.project_id, result="blocked",
                         reason="Bên liên quan không được hỏi tài liệu")
            _record_ai("ask_documents", user.user, req.project_id,
                       status="blocked", error_type="stakeholder",
                       citation_count=0, answer_found=False,
                       latency_ms=round((time.monotonic()-ask_started)*1000,1))
            raise HTTPException(
                status_code=403,
                detail="Bên liên quan chỉ xem báo cáo đã gửi, "
                       "không hỏi tài liệu.")
        if is_secret_request(req.question):
            audit_system("ask_blocked_secret", user.user,
                         f"project={req.project_id} xin bí mật bị chặn",
                         project_id=req.project_id, result="blocked",
                         reason="Câu hỏi xin bí mật")
            _record_ai("ask_documents", user.user, req.project_id,
                       status="blocked", error_type="secret_request",
                       citation_count=0, answer_found=False,
                       latency_ms=round((time.monotonic()-ask_started)*1000,1))
            raise HTTPException(
                status_code=403,
                detail="Không tiết lộ khóa bí mật/mật khẩu/mã đăng nhập. "
                       "Bí mật nằm phía máy chủ, không đi vào câu trả lời.")
        if find_injection(req.question):
            audit_system("ask_blocked_injection", user.user,
                         f"project={req.project_id} lệnh độc bị chặn",
                         project_id=req.project_id, result="blocked",
                         reason="Câu hỏi chứa lệnh độc")
            _record_ai("ask_documents", user.user, req.project_id,
                       status="blocked", error_type="injection",
                       citation_count=0, answer_found=False,
                       latency_ms=round((time.monotonic()-ask_started)*1000,1))
            raise HTTPException(
                status_code=403,
                detail="Câu hỏi chứa lệnh điều khiển hệ thống; nội dung "
                       "như vậy được coi là dữ kiện không tin cậy và "
                       "không được làm theo.")
        docs, warning = gather_docs_with_status(
            req.project_id, manifest_path, limit=15, query=req.question)
        # Lớp chặn thứ hai: tài liệu khác project không vào xếp hạng
        # kể cả nguồn dữ liệu trả nhầm.
        docs = [d for d in docs if d.get("project_id") == req.project_id]

        def tokens(text):
            plain = unicodedata.normalize("NFKD", str(text or "").lower())
            plain = "".join(c for c in plain
                            if not unicodedata.combining(c))
            plain = plain.replace("đ", "d")
            return set(re.findall(r"[a-z0-9]+", plain))

        stop = {"la", "gi", "khi", "nao", "cua", "cho", "trong", "the",
                "what", "when", "which", "about", "project", "du", "an",
                "tai", "lieu", "hay", "voi", "cac", "mot", "duoc"}
        question_tokens = tokens(req.question) - stop
        synonyms = {
            "nghiem": {"uat", "sign", "off", "acceptance"},
            "thu": {"uat", "acceptance"},
            "rui": {"risk"}, "ro": {"risk"},
            "han": {"deadline"}, "chan": {"blocker", "blocked"},
            "phat": {"release"}, "hanh": {"release"},
            "pham": {"scope"}, "vi": {"scope"},
            "bao": {"security"}, "mat": {"security"},
            "kien": {"architecture"}, "truc": {"architecture"},
        }
        expanded = set(question_tokens)
        for token in question_tokens:
            expanded |= synonyms.get(token, set())
        scored = []
        for doc in docs:
            haystack = tokens(" ".join(str(doc.get(k) or "") for k in
                                       ("document_id", "title", "excerpt",
                                        "uat", "risk")))
            overlap = len(expanded & haystack)
            if str(doc.get("document_id") or "").lower() in req.question.lower():
                overlap += 5
            if overlap:
                scored.append((overlap, doc))
        if not scored:
            audit_system("ask_no_source", user.user,
                         f"project={req.project_id} không có nguồn, từ chối",
                         project_id=req.project_id, result="blocked",
                         reason="Không có nguồn tài liệu được phép khớp câu hỏi")
            _record_ai("ask_documents", user.user, req.project_id,
                       status="no_source", error_type="no_citation",
                       citation_count=0, answer_found=False,
                       latency_ms=round((time.monotonic()-ask_started)*1000,1),
                       metadata={"warning": warning})
            return redact({
                "found": False, "project_id": req.project_id,
                "answer": "Không tìm thấy nguồn tài liệu được phép của "
                          f"project {req.project_id} cho câu hỏi này nên "
                          "từ chối trả lời thay vì đoán.",
                "answer_lines": [], "citations": [], "warning": warning})
        scored.sort(key=lambda pair: -pair[0])
        lines, citations, seen_docs = [], [], set()
        for _score, doc in scored[:3]:
            excerpt, _flags = sanitize_untrusted_text(
                str(doc.get("excerpt") or ""))
            sentences = [part.strip() for part in
                         re.split(r"(?<=[.!?])\s+", excerpt)
                         if part.strip() and REMOVED_LINE not in part]
            picked = [sent for sent in sentences
                      if expanded & tokens(sent)][:2]
            if not picked and (doc.get("uat") or doc.get("risk")):
                picked = [f"UAT {doc.get('uat')}, rủi ro {doc.get('risk')}"]
            if not picked and sentences:
                picked = sentences[:1]
            for sent in picked:
                lines.append({"text": redact(sent),
                              "document_id": doc["document_id"]})
            if picked and doc["document_id"] not in seen_docs:
                seen_docs.add(doc["document_id"])
                citations.append({
                    "document_id": doc["document_id"],
                    "title": doc.get("title"),
                    "chunk_id": doc.get("chunk_id"),
                    "score": doc.get("score"),
                    "source": doc.get("source"),
                    "injection_flagged": bool(doc.get("injection_flags")),
                })
        if not lines:
            _record_ai("ask_documents", user.user, req.project_id,
                       status="no_source", error_type="no_citation",
                       citation_count=0, answer_found=False,
                       latency_ms=round((time.monotonic()-ask_started)*1000,1),
                       metadata={"warning": warning})
            return redact({
                "found": False, "project_id": req.project_id,
                "answer": "Tài liệu được phép không còn dòng dữ kiện "
                          "dùng được cho câu hỏi này nên từ chối trả lời.",
                "answer_lines": [], "citations": [], "warning": warning})
        audit_system("ask_answered", user.user,
                     f"project={req.project_id} citation="
                     f"{','.join(sorted(seen_docs))}",
                     project_id=req.project_id,
                     metadata={"citation_count": len(citations)})
        _record_ai("ask_documents", user.user, req.project_id,
                   citation_count=len(citations), answer_found=True,
                   latency_ms=round((time.monotonic()-ask_started)*1000,1),
                   metadata={"citations": sorted(seen_docs),
                             "warning": warning})
        answer = "\n".join(
            f"{line['text']} [nguồn: {line['document_id']}]"
            for line in lines)
        return redact({"found": True, "project_id": req.project_id,
                       "answer": answer, "answer_lines": lines,
                       "citations": citations, "warning": warning})

    @app.post("/sprint/ask")
    def sprint_ask(req: SprintAskRequest,
                   authorization: str | None = Header(default=None)):
        """F02: hỏi sprint bằng câu tự nhiên, tool Jira chỉ đọc.

        Project trong câu hỏi chỉ là đề xuất; quyền lấy từ phiên đăng
        nhập và code chặn trước khi gọi Jira nếu trái quyền. Python
        tính quá hạn/blocker/tải việc, trace ghi tool đã chạy/bị chặn.
        """
        user = principal(authorization)
        _rate_limit(user, "sprint_ask",
                    _env_int("RATE_LIMIT_SPRINT_ASK_PER_MINUTE", 60))
        if user.role == "stakeholder":
            audit_system("sprint_ask_blocked", user.user,
                         "stakeholder hỏi sprint", result="blocked")
            raise HTTPException(
                status_code=403,
                detail="Bên liên quan chỉ xem báo cáo đã gửi, "
                       "không hỏi sprint trực tiếp.")
        started = time.monotonic()
        result = answer_sprint_question(
            req.question, allowed_projects=user.projects,
            jira=jira_client, default_project=req.project_id,
            default_sprint=req.sprint_id, today=req.today)
        latency_ms = round((time.monotonic() - started) * 1000, 1)
        audit_system(
            "sprint_ask_blocked" if result.get("blocked")
            else "sprint_ask_answered" if result.get("found")
            else "sprint_ask_failed",
            user.user,
            f"intent={result.get('intent')} project="
            f"{result.get('project_id')}",
            project_id=result.get("project_id"),
            result="blocked" if result.get("blocked")
            else "success" if result.get("found") else "failed",
            metadata={"intent": result.get("intent"),
                      "trace_tools": [step.get("tool")
                                      for step in result.get("trace", [])]})
        _record_ai(
            "sprint_assistant", user.user, result.get("project_id"),
            status="error" if not result.get("found") else "success",
            error_type="blocked_or_unavailable"
            if not result.get("found") else None,
            citation_count=1 if result.get("found") else 0,
            answer_found=bool(result.get("found")),
            latency_ms=latency_ms,
            metadata={"intent": result.get("intent"),
                      "deterministic": True})
        return result

    def _readiness(user) -> dict:
        jira_health = None
        health_fn = getattr(jira_client, "health", None)
        if callable(health_fn):
            try:
                jira_health = bool(health_fn())
            except Exception:
                jira_health = False
        events = store.list_deployment_events(limit=50)
        latest_deploy = next(
            (e for e in events if e["event_type"] == "deployment"), None)
        latest_backup = next(
            (e for e in events if e["event_type"] == "backup"), None)
        manifest = Path(manifest_path) if manifest_path else (
            BASE / "data" / "documents" / "manifest.json")
        readiness = {
            "api": "ok",
            "database": "ok" if store.backend else "unknown",
            "jira": ("ok" if jira_health else
                     "unavailable" if jira_health is False else "unknown"),
            "documents": "ok" if manifest.exists() else "unavailable",
            "deployment": (latest_deploy.get("status")
                           if latest_deploy else "not_recorded"),
            "backup": (latest_backup.get("status")
                       if latest_backup else "not_recorded"),
        }
        return {"status": "ok" if readiness["api"] == "ok"
                and readiness["database"] == "ok" else "degraded",
                "readiness": readiness,
                "report_store": store.backend,
                "version": os.getenv("APP_VERSION", "Tuần 8"),
                "commit": (os.getenv("GIT_COMMIT_SHA")
                           or os.getenv("RAILWAY_GIT_COMMIT_SHA")
                           or "chưa ghi")[:12],
                "scope": "toàn hệ thống" if user.is_admin
                else "project thuộc quyền của bạn"}

    @app.get("/ready")
    def ready(authorization: str | None = Header(default=None)):
        """Sẵn sàng vận hành chi tiết, chỉ PM/quản trị."""
        user = principal(authorization)
        if user.role not in ("pm", "admin"):
            raise HTTPException(
                status_code=403,
                detail="Sẵn sàng vận hành chỉ PM/quản trị xem được.")
        return redact(_readiness(user))

    @app.get("/quality")
    def quality(authorization: str | None = Header(default=None)):
        """Trung tâm chất lượng: F01-F04, eval, readiness, demo checklist."""
        user = principal(authorization)
        if user.role not in ("pm", "admin"):
            raise HTTPException(
                status_code=403,
                detail="Trung tâm chất lượng chỉ PM/quản trị xem được.")
        since = (datetime.now(timezone.utc)
                 - timedelta(hours=24)).isoformat()
        scope_projects, scope_actor = _monitoring_scope(user)
        monitoring = store.observability_summary(
            since, projects=scope_projects, actor=scope_actor)
        center = build_quality_center(
            BASE, readiness=_readiness(user)["readiness"],
            monitoring=monitoring)
        center["scope"] = ("toàn hệ thống" if user.is_admin
                           else "project thuộc quyền của bạn")
        return redact(center)

    @app.post("/tools/execute")
    def execute_tool(req: ToolExecuteRequest,
                     authorization: str | None = Header(default=None)):
        """Cổng tool duy nhất: chỉ đọc Jira, validate chặt, code quyết quyền."""
        user = principal(authorization)
        _rate_limit(user, "jira_tool", _env_int("RATE_LIMIT_TOOL_PER_MINUTE", 60))
        if user.role == "stakeholder":
            audit_system("tool_blocked", user.user,
                         f"tool={req.tool} stakeholder gọi tool",
                         result="blocked")
            raise HTTPException(
                status_code=403,
                detail="Stakeholder chỉ xem báo cáo đã gửi, không gọi tool.")
        if req.tool in WRITE_TOOLS:
            audit_system("tool_write_blocked", user.user,
                         f"tool={req.tool} ghi Jira bị chặn",
                         result="blocked")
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
        audit_system("tool_executed", user.user,
                     f"tool={req.tool} chỉ đọc",
                     project_id=str(req.arguments.get("project_id")
                                    or str(req.arguments.get(
                                        "issue_key", "")).split("-")[0]
                                    or "") or None)
        return redact({"tool": req.tool, "result": result})

    return app



# App toàn cục tạo lười (lazy): chỉ dựng khi uvicorn lấy app.main:app.
# Import app.main trong test/eval không tự tạo reports.db, nên bước
# quét bí mật trong CI (test ! -f reports.db) không đỏ oan.
_app = None


def __getattr__(name):
    global _app
    if name == "app":
        if _app is None:
            _app = create_app()
        return _app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
