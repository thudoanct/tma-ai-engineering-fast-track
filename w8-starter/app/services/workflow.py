"""Workflow Tuần 6 giữ nguyên, gia cố Tuần 7 (F03+F04 + security).

Tuần 7 thêm: trace/audit che secret, cờ injection trong bằng chứng,
kiểm fact/citation bằng code trước khi gửi (claim không nguồn hoặc
citation bịa -> chặn gửi 409), actor thật từ bearer token ghi audit.
Quyền project/vai trò kiểm ở app/main.py trước khi vào workflow;
kiểm allowed_project ở đây là lớp chặn thứ hai.

Workflow gốc: gom bằng chứng -> soạn nháp -> chờ duyệt.

Máy trạng thái ép bằng code:
    draft --submit--> awaiting_review --approve--> approved --send--> sent
                            |
                            +--reject--> rejected --revise--> draft
Chỉ approved mới gửi được; gửi mô phỏng ghi audit log. Chuyển trạng
thái sai -> ConflictError (API trả 409). Trái quyền -> PermissionError
(API trả 403), không lộ dữ kiện project khác.

Nguyên tắc giữ nguyên từ Tuần 5: code kiểm quyền + trạng thái, Python
tính số (analysis), model chỉ viết văn; một nguồn lỗi thì ghi missing
evidence, không bịa (partial failure an toàn).
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from app.services.analysis import summarize_sprint
from app.services.crypto_audit import (
    GENESIS_HASH,
    compute_entry_hash,
    decrypt_text,
    encrypt_text,
    verify_audit_chain_detailed,
)
from app.services.docs_evidence import gather_docs_with_status
from app.services.jira_client import JiraAccessDenied, JiraNotFound, JiraUnavailable
from app.services.security import redact, sanitize_untrusted_text, verify_report_facts
from app.services.trace import client_ip_var, request_id_var, request_started_var, user_agent_var


class ConflictError(Exception):
    """Chuyển trạng thái không hợp lệ (API 409)."""


class NotFoundError(Exception):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ReportStore:
    """Kho báo cáo + audit log.

    Kho chính: PostgreSQL khi có DATABASE_URL (cùng db pgvector
    Tuần 3-4, cổng 5432). Mỗi thao tác mở một kết nối riêng nên
    nhiều PM tạo/duyệt/gửi cùng lúc không xếp hàng ghi như SQLite;
    chuyển trạng thái dùng UPDATE ... WHERE status = trạng thái cũ
    (save_if_status) nên hai lượt duyệt/gửi đua nhau chỉ một lượt
    thắng, lượt còn lại nhận ConflictError 409. Bảng reports và
    audit_log tự tạo nếu chưa có.

    Dự phòng: SQLite khi truyền db_path rõ ràng (test bản giả, eval)
    hoặc khi không có DATABASE_URL (CI không cần db vẫn xanh).
    SQLite chỉ là đường dự phòng test, không phải kho chính.
    """

    def __init__(self, db_path: str | Path | None = None,
                 database_url: str | None = None, connect_fn=None):
        if database_url is None and db_path is None:
            database_url = os.environ.get("DATABASE_URL", "").strip() or None
        self.database_url = database_url
        self.backend = "postgresql" if database_url else "sqlite"
        self.db_path = str(db_path) if db_path is not None else None
        self._connect_fn = connect_fn
        if self.backend == "postgresql":
            self._init_postgres()
        else:
            if self.db_path is None:
                self.db_path = "reports.db"
            with self._conn() as c:
                c.execute(
                    """CREATE TABLE IF NOT EXISTS reports(
                        id TEXT PRIMARY KEY, project_id TEXT, status TEXT,
                        reviewer TEXT, reject_reason TEXT, draft TEXT,
                        evidence TEXT, trace TEXT, created_at TEXT, updated_at TEXT)"""
                )
                c.execute(
                    """CREATE TABLE IF NOT EXISTS audit_log(
                        id INTEGER PRIMARY KEY AUTOINCREMENT, report_id TEXT,
                        action TEXT, actor TEXT, detail TEXT, at TEXT)"""
                )
                c.execute(
                    """CREATE TABLE IF NOT EXISTS report_comments(
                        id INTEGER PRIMARY KEY AUTOINCREMENT, report_id TEXT,
                        author TEXT, role TEXT, body TEXT, at TEXT)"""
                )
                for stmt in (
                    "CREATE INDEX IF NOT EXISTS idx_reports_project_status_created "
                    "ON reports(project_id, status, created_at DESC)",
                    "CREATE INDEX IF NOT EXISTS idx_reports_project_updated "
                    "ON reports(project_id, updated_at)",
                    "CREATE INDEX IF NOT EXISTS idx_reports_assignee "
                    "ON reports(json_extract(draft, '$.assignee'))",
                    "CREATE INDEX IF NOT EXISTS idx_reports_sprint "
                    "ON reports(json_extract(evidence, '$.sprint_id'))",
                ):
                    c.execute(stmt)
                c.execute(
                    """CREATE TABLE IF NOT EXISTS report_schedules(
                        project_id TEXT PRIMARY KEY, enabled INTEGER,
                        weekday INTEGER, time_text TEXT, sprint_id INTEGER,
                        next_run_at TEXT, updated_by TEXT, updated_at TEXT)"""
                )
                # Patch 05: lịch ghi lần chạy gần nhất + lỗi gần nhất.
                cols = {row[1] for row in c.execute(
                    "PRAGMA table_info(report_schedules)")}
                for col in ("last_run_at", "last_status", "last_error",
                            "last_report_id"):
                    if col not in cols:
                        c.execute(
                            f"ALTER TABLE report_schedules ADD COLUMN {col} TEXT")
                # Patch 02: phiên đăng nhập phía máy chủ (chỉ lưu băm
                # mã làm mới) + khóa tạm khi đăng nhập sai nhiều lần.
                c.execute(
                    """CREATE TABLE IF NOT EXISTS auth_sessions(
                        id TEXT PRIMARY KEY, username TEXT,
                        refresh_hash TEXT, prev_refresh_hash TEXT,
                        created_at TEXT, expires_at TEXT,
                        last_used_at TEXT, revoked_at TEXT)"""
                )
                c.execute(
                    "CREATE INDEX IF NOT EXISTS idx_auth_sessions_user "
                    "ON auth_sessions(username)")
                c.execute(
                    """CREATE TABLE IF NOT EXISTS auth_login_attempts(
                        attempt_key TEXT PRIMARY KEY, failed_count INTEGER,
                        locked_until TEXT, updated_at TEXT)"""
                )
                # Patch 07: nhật ký toàn hệ thống (project/kết quả/mã
                # truy vết) + quản trị quyền runtime lưu kho.
                audit_cols = {row[1] for row in c.execute(
                    "PRAGMA table_info(audit_log)")}
                for col in ("project_id", "result", "request_id",
                            "target_type", "target_id"):
                    if col not in audit_cols:
                        c.execute(
                            f"ALTER TABLE audit_log ADD COLUMN {col} TEXT")
                for stmt in (
                    "CREATE INDEX IF NOT EXISTS idx_audit_at "
                    "ON audit_log(at DESC, id DESC)",
                    "CREATE INDEX IF NOT EXISTS idx_audit_actor "
                    "ON audit_log(actor, at DESC)",
                    "CREATE INDEX IF NOT EXISTS idx_audit_action "
                    "ON audit_log(action, at DESC)",
                    "CREATE INDEX IF NOT EXISTS idx_audit_project "
                    "ON audit_log(project_id, at DESC)",
                    "CREATE INDEX IF NOT EXISTS idx_reports_creator "
                    "ON reports(json_extract(draft, '$.created_by'))",
                ):
                    c.execute(stmt)
                c.execute(
                    """CREATE TABLE IF NOT EXISTS user_overrides(
                        username TEXT PRIMARY KEY, role TEXT,
                        projects TEXT, disabled INTEGER, reason TEXT,
                        updated_by TEXT, updated_at TEXT)"""
                )
                # Patch 08: lịch sử triển khai/sao lưu/khôi phục/quay lại.
                c.execute(
                    """CREATE TABLE IF NOT EXISTS deployment_events(
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        event_type TEXT, environment TEXT, version TEXT,
                        commit_sha TEXT, branch TEXT, actor TEXT,
                        status TEXT, detail TEXT, log_url TEXT,
                        steps TEXT, created_at TEXT, finished_at TEXT)"""
                )
                # Patch 11+12: chống phát lại mã MFA; nhật ký chỉ ghi
                # thêm bằng chuỗi băm + trigger chặn sửa/xóa.
                c.execute(
                    """CREATE TABLE IF NOT EXISTS auth_mfa_counters(
                        username TEXT PRIMARY KEY,
                        last_counter INTEGER, updated_at TEXT)""")
                audit_cols = {row[1] for row in c.execute(
                    "PRAGMA table_info(audit_log)")}
                for col in ("prev_hash", "entry_hash"):
                    if col not in audit_cols:
                        c.execute(
                            f"ALTER TABLE audit_log ADD COLUMN {col} TEXT")
                audit_cols = {row[1] for row in c.execute(
                    "PRAGMA table_info(audit_log)")}
                if "metadata" not in audit_cols:
                    c.execute(
                        "ALTER TABLE audit_log ADD COLUMN metadata TEXT")
                c.execute(
                    """CREATE TABLE IF NOT EXISTS system_events(
                        id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT,
                        level TEXT, event TEXT, component TEXT,
                        message TEXT, actor TEXT, project_id TEXT,
                        request_id TEXT, status_code INTEGER,
                        duration_ms REAL, metadata TEXT)""")
                c.execute(
                    """CREATE TABLE IF NOT EXISTS ai_usage_events(
                        id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT,
                        feature TEXT, model TEXT, actor TEXT,
                        project_id TEXT, request_id TEXT, status TEXT,
                        error_type TEXT, prompt_tokens INTEGER,
                        completion_tokens INTEGER, total_tokens INTEGER,
                        estimated_cost_usd REAL, latency_ms REAL,
                        citation_count INTEGER, answer_found INTEGER,
                        metadata TEXT)""")
                for stmt in (
                    "CREATE INDEX IF NOT EXISTS idx_audit_request "
                    "ON audit_log(request_id)",
                    "CREATE INDEX IF NOT EXISTS idx_system_events_at "
                    "ON system_events(at DESC, id DESC)",
                    "CREATE INDEX IF NOT EXISTS idx_system_events_request "
                    "ON system_events(request_id)",
                    "CREATE INDEX IF NOT EXISTS idx_system_events_level "
                    "ON system_events(level, at DESC)",
                    "CREATE INDEX IF NOT EXISTS idx_ai_usage_at "
                    "ON ai_usage_events(at DESC, id DESC)",
                    "CREATE INDEX IF NOT EXISTS idx_ai_usage_feature "
                    "ON ai_usage_events(feature, at DESC)",
                    "CREATE INDEX IF NOT EXISTS idx_ai_usage_project "
                    "ON ai_usage_events(project_id, at DESC)",
                ):
                    c.execute(stmt)
                for stmt in (
                    "CREATE TRIGGER IF NOT EXISTS audit_log_no_update "
                    "BEFORE UPDATE ON audit_log BEGIN "
                    "SELECT RAISE(ABORT, 'audit_log chi ghi them'); END",
                    "CREATE TRIGGER IF NOT EXISTS audit_log_no_delete "
                    "BEFORE DELETE ON audit_log BEGIN "
                    "SELECT RAISE(ABORT, 'audit_log chi ghi them'); END",
                ):
                    c.execute(stmt)

    # --- kết nối ---
    def _conn(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _pg_conn(self):
        if self._connect_fn is not None:
            return self._connect_fn(self.database_url)
        import psycopg

        return psycopg.connect(self.database_url, connect_timeout=5)

    def _init_postgres(self, attempts: int = 15) -> None:
        # Compose: db có thể chưa sẵn sàng khi app khởi động, thử lại
        # có giới hạn thay vì sập ngay. Hết lượt thì báo lỗi rõ.
        last_exc = None
        for attempt in range(attempts):
            try:
                with self._pg_conn() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """CREATE TABLE IF NOT EXISTS reports(
                                id TEXT PRIMARY KEY, project_id TEXT,
                                status TEXT, reviewer TEXT,
                                reject_reason TEXT, draft JSONB,
                                evidence JSONB, trace JSONB,
                                created_at TEXT, updated_at TEXT)"""
                        )
                        cur.execute(
                            """CREATE TABLE IF NOT EXISTS audit_log(
                                id BIGSERIAL PRIMARY KEY, report_id TEXT,
                                action TEXT, actor TEXT, detail TEXT,
                                at TEXT)"""
                        )
                        cur.execute(
                            "CREATE INDEX IF NOT EXISTS idx_audit_report "
                            "ON audit_log(report_id, id)"
                        )
                        for stmt in (
                            "CREATE INDEX IF NOT EXISTS "
                            "idx_reports_project_status_created ON reports"
                            "(project_id, status, created_at DESC)",
                            "CREATE INDEX IF NOT EXISTS "
                            "idx_reports_project_updated ON reports"
                            "(project_id, updated_at)",
                            "CREATE INDEX IF NOT EXISTS idx_reports_assignee "
                            "ON reports((draft->>'assignee'))",
                            "CREATE INDEX IF NOT EXISTS idx_reports_creator "
                            "ON reports((draft->>'created_by'))",
                            "CREATE INDEX IF NOT EXISTS idx_reports_sprint "
                            "ON reports(((evidence->>'sprint_id')::int))",
                        ):
                            cur.execute(stmt)
                        cur.execute(
                            """CREATE TABLE IF NOT EXISTS report_comments(
                                id BIGSERIAL PRIMARY KEY, report_id TEXT,
                                author TEXT, role TEXT, body TEXT, at TEXT)"""
                        )
                        cur.execute(
                            """CREATE TABLE IF NOT EXISTS report_schedules(
                                project_id TEXT PRIMARY KEY, enabled INTEGER,
                                weekday INTEGER, time_text TEXT,
                                sprint_id INTEGER, next_run_at TEXT,
                                updated_by TEXT, updated_at TEXT)"""
                        )
                        for col in ("last_run_at", "last_status",
                                    "last_error", "last_report_id"):
                            cur.execute(
                                "ALTER TABLE report_schedules "
                                f"ADD COLUMN IF NOT EXISTS {col} TEXT")
                        cur.execute(
                            """CREATE TABLE IF NOT EXISTS auth_sessions(
                                id TEXT PRIMARY KEY, username TEXT,
                                refresh_hash TEXT, prev_refresh_hash TEXT,
                                created_at TEXT, expires_at TEXT,
                                last_used_at TEXT, revoked_at TEXT)"""
                        )
                        cur.execute(
                            "CREATE INDEX IF NOT EXISTS "
                            "idx_auth_sessions_user "
                            "ON auth_sessions(username)")
                        cur.execute(
                            """CREATE TABLE IF NOT EXISTS
                            auth_login_attempts(
                                attempt_key TEXT PRIMARY KEY,
                                failed_count INTEGER, locked_until TEXT,
                                updated_at TEXT)"""
                        )
                        for col in ("project_id", "result", "request_id",
                                    "target_type", "target_id"):
                            cur.execute(
                                "ALTER TABLE audit_log ADD COLUMN "
                                f"IF NOT EXISTS {col} TEXT")
                        for stmt in (
                            "CREATE INDEX IF NOT EXISTS idx_audit_at "
                            "ON audit_log(at DESC, id DESC)",
                            "CREATE INDEX IF NOT EXISTS idx_audit_actor "
                            "ON audit_log(actor, at DESC)",
                            "CREATE INDEX IF NOT EXISTS idx_audit_action "
                            "ON audit_log(action, at DESC)",
                            "CREATE INDEX IF NOT EXISTS idx_audit_project "
                            "ON audit_log(project_id, at DESC)",
                        ):
                            cur.execute(stmt)
                        cur.execute(
                            """CREATE TABLE IF NOT EXISTS user_overrides(
                                username TEXT PRIMARY KEY, role TEXT,
                                projects TEXT, disabled INTEGER,
                                reason TEXT, updated_by TEXT,
                                updated_at TEXT)"""
                        )
                        cur.execute(
                            """CREATE TABLE IF NOT EXISTS
                            deployment_events(
                                id BIGSERIAL PRIMARY KEY,
                                event_type TEXT, environment TEXT,
                                version TEXT, commit_sha TEXT, branch TEXT,
                                actor TEXT, status TEXT, detail TEXT,
                                log_url TEXT, steps TEXT,
                                created_at TEXT, finished_at TEXT)"""
                        )
                        cur.execute(
                            """CREATE TABLE IF NOT EXISTS
                            auth_mfa_counters(
                                username TEXT PRIMARY KEY,
                                last_counter BIGINT, updated_at TEXT)""")
                        for col in ("prev_hash", "entry_hash"):
                            cur.execute(
                                "ALTER TABLE audit_log ADD COLUMN "
                                f"IF NOT EXISTS {col} TEXT")
                        cur.execute(
                            "ALTER TABLE audit_log ADD COLUMN "
                            "IF NOT EXISTS metadata TEXT")
                        cur.execute(
                            """CREATE TABLE IF NOT EXISTS system_events(
                                id BIGSERIAL PRIMARY KEY, at TEXT,
                                level TEXT, event TEXT, component TEXT,
                                message TEXT, actor TEXT, project_id TEXT,
                                request_id TEXT, status_code INTEGER,
                                duration_ms DOUBLE PRECISION,
                                metadata TEXT)""")
                        cur.execute(
                            """CREATE TABLE IF NOT EXISTS ai_usage_events(
                                id BIGSERIAL PRIMARY KEY, at TEXT,
                                feature TEXT, model TEXT, actor TEXT,
                                project_id TEXT, request_id TEXT,
                                status TEXT, error_type TEXT,
                                prompt_tokens BIGINT,
                                completion_tokens BIGINT,
                                total_tokens BIGINT,
                                estimated_cost_usd DOUBLE PRECISION,
                                latency_ms DOUBLE PRECISION,
                                citation_count INTEGER,
                                answer_found INTEGER, metadata TEXT)""")
                        for stmt in (
                            "CREATE INDEX IF NOT EXISTS "
                            "idx_audit_request ON audit_log(request_id)",
                            "CREATE INDEX IF NOT EXISTS "
                            "idx_system_events_at ON system_events"
                            "(at DESC, id DESC)",
                            "CREATE INDEX IF NOT EXISTS "
                            "idx_system_events_request ON system_events"
                            "(request_id)",
                            "CREATE INDEX IF NOT EXISTS "
                            "idx_system_events_level ON system_events"
                            "(level, at DESC)",
                            "CREATE INDEX IF NOT EXISTS idx_ai_usage_at "
                            "ON ai_usage_events(at DESC, id DESC)",
                            "CREATE INDEX IF NOT EXISTS "
                            "idx_ai_usage_feature ON ai_usage_events"
                            "(feature, at DESC)",
                            "CREATE INDEX IF NOT EXISTS "
                            "idx_ai_usage_project ON ai_usage_events"
                            "(project_id, at DESC)",
                        ):
                            cur.execute(stmt)
                        cur.execute(
                            """CREATE OR REPLACE FUNCTION
                            audit_log_append_only() RETURNS trigger AS $$
                            BEGIN
                              RAISE EXCEPTION 'audit_log chi ghi them';
                            END; $$ LANGUAGE plpgsql""")
                        cur.execute(
                            "DROP TRIGGER IF EXISTS audit_log_no_update "
                            "ON audit_log")
                        cur.execute(
                            "DROP TRIGGER IF EXISTS audit_log_no_delete "
                            "ON audit_log")
                        cur.execute(
                            "CREATE TRIGGER audit_log_no_update BEFORE "
                            "UPDATE ON audit_log FOR EACH ROW EXECUTE "
                            "FUNCTION audit_log_append_only()")
                        cur.execute(
                            "CREATE TRIGGER audit_log_no_delete BEFORE "
                            "DELETE ON audit_log FOR EACH ROW EXECUTE "
                            "FUNCTION audit_log_append_only()")
                    conn.commit()
                return
            except Exception as exc:  # db chưa lên: chờ rồi thử lại
                last_exc = exc
                if attempt < attempts - 1:
                    time.sleep(1.0)
        raise RuntimeError(
            "Không kết nối được PostgreSQL kho báo cáo qua DATABASE_URL "
            f"sau {attempts} lần thử: {last_exc}"
        )

    @staticmethod
    def _values(report: dict) -> tuple:
        return (
            report["id"], report["project_id"], report["status"],
            report.get("reviewer"), report.get("reject_reason"),
            json.dumps(redact(report["draft"]), ensure_ascii=False),
            json.dumps(redact(report["evidence"]), ensure_ascii=False),
            json.dumps(redact(report["trace"]), ensure_ascii=False),
            report["created_at"], _now(),
        )

    @staticmethod
    def _row_to_report(row) -> dict:
        def load(value):
            return value if isinstance(value, (dict, list)) else json.loads(value)

        return {
            "id": row["id"], "project_id": row["project_id"],
            "status": row["status"], "reviewer": row["reviewer"],
            "reject_reason": row["reject_reason"],
            "draft": load(row["draft"]), "evidence": load(row["evidence"]),
            "trace": load(row["trace"]), "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def save(self, report: dict) -> None:
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """INSERT INTO reports VALUES
                           (%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s,%s)
                           ON CONFLICT (id) DO UPDATE SET
                             project_id=EXCLUDED.project_id,
                             status=EXCLUDED.status,
                             reviewer=EXCLUDED.reviewer,
                             reject_reason=EXCLUDED.reject_reason,
                             draft=EXCLUDED.draft,
                             evidence=EXCLUDED.evidence,
                             trace=EXCLUDED.trace,
                             updated_at=EXCLUDED.updated_at""",
                        self._values(report),
                    )
                conn.commit()
            return
        with self._conn() as c:
            c.execute(
                "INSERT OR REPLACE INTO reports VALUES (?,?,?,?,?,?,?,?,?,?)",
                self._values(report),
            )

    def save_if_status(self, report: dict, expected_status: str) -> bool:
        """Ghi chuyển trạng thái chỉ khi trạng thái trong kho vẫn là
        expected_status. Hai PM duyệt/gửi cùng lúc: chỉ một lượt ghi
        được, lượt còn lại trả False để workflow báo 409."""
        values = self._values(report)
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """UPDATE reports SET project_id=%s, status=%s,
                             reviewer=%s, reject_reason=%s,
                             draft=%s::jsonb, evidence=%s::jsonb,
                             trace=%s::jsonb, updated_at=%s
                           WHERE id=%s AND status=%s""",
                        (values[1], values[2], values[3], values[4],
                         values[5], values[6], values[7], values[9],
                         values[0], expected_status),
                    )
                    changed = cur.rowcount
                conn.commit()
            return changed == 1
        with self._conn() as c:
            cur = c.execute(
                """UPDATE reports SET project_id=?, status=?, reviewer=?,
                     reject_reason=?, draft=?, evidence=?, trace=?,
                     updated_at=? WHERE id=? AND status=?""",
                (values[1], values[2], values[3], values[4], values[5],
                 values[6], values[7], values[9], values[0], expected_status),
            )
            return cur.rowcount == 1

    def get(self, report_id: str) -> dict | None:
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT id, project_id, status, reviewer, "
                        "reject_reason, draft, evidence, trace, "
                        "created_at, updated_at FROM reports WHERE id=%s",
                        (report_id,),
                    )
                    row = cur.fetchone()
                    if row is None:
                        return None
                    cols = [d[0] for d in cur.description]
            return self._row_to_report(dict(zip(cols, row)))
        with self._conn() as c:
            row = c.execute("SELECT * FROM reports WHERE id=?", (report_id,)).fetchone()
        if row is None:
            return None
        return self._row_to_report(row)

    def _report_where(self, project_ids, *, status=None, q=None,
                      assignee=None, reviewer=None, queue_user=None, sla_overdue_before=None,
                      project_id=None, sprint_id=None, creator=None,
                      created_from=None, created_to=None,
                      updated_from=None, updated_to=None,
                      has_blocker=False, has_overdue=False,
                      missing_evidence=False, freshness_changed=False):
        """Dựng WHERE dùng chung cho danh sách + facet, hai backend.

        Mọi lọc chạy trong SQL và chỉ trong project của token, nên
        kho trăm ngàn bản vẫn chỉ trả một trang. Tìm q quét mã, nội
        dung nháp và bằng chứng (chứa issue key/citation/từ khóa).
        """
        pg = self.backend == "postgresql"
        ph = "%s" if pg else "?"
        where = [f"project_id = ANY({ph})" if pg else
                 f"project_id IN ({','.join('?' * len(project_ids))})"]
        params: list = [project_ids] if pg else list(project_ids)
        def add(clause, value):
            where.append(clause)
            params.append(value)
        if project_id:
            add(f"project_id = {ph}", project_id)
        if status:
            add(f"status = {ph}", status)
        if q:
            like = "ILIKE" if pg else "LIKE"
            cast = "::text" if pg else ""
            escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where.append(f"(id {like} {ph} ESCAPE '\\' OR draft{cast} {like} {ph} ESCAPE '\\' "
                         f"OR evidence{cast} {like} {ph} ESCAPE '\\')")
            params.extend([f"%{escaped}%"] * 3)
        if assignee:
            add(f"draft->>'assignee' = {ph}" if pg else
                f"json_extract(draft, '$.assignee') = {ph}", assignee)
        if reviewer:
            # Lọc "người duyệt": bản đã duyệt/từ chối/gửi khớp người
            # duyệt thật; bản chờ duyệt khớp người được gán. Không
            # lấy assignee cũ của bản đã xử lý làm người duyệt.
            assignee_expr = ("draft->>'assignee'" if pg else
                             "json_extract(draft, '$.assignee')")
            where.append(
                f"((status IN ('approved','rejected','sent') "
                f"AND reviewer = {ph}) OR "
                f"(status = 'awaiting_review' AND {assignee_expr} = {ph}))")
            params.extend([reviewer, reviewer])
        if queue_user:
            # Hàng chờ PM: đang chờ duyệt và (gán cho tôi hoặc chưa gán).
            # Bản gán cho PM khác không chen vào hàng chờ của tôi.
            assignee_expr = ("draft->>'assignee'" if pg else
                             "json_extract(draft, '$.assignee')")
            where.append(
                f"status = 'awaiting_review' AND "
                f"({assignee_expr} = {ph} OR {assignee_expr} IS NULL "
                f"OR {assignee_expr} = '')")
            params.append(queue_user)
        if creator:
            add(f"draft->>'created_by' = {ph}" if pg else
                f"json_extract(draft, '$.created_by') = {ph}", creator)
        if sprint_id is not None:
            add("COALESCE((evidence->>'sprint_id')::int, 12) = %s" if pg else
                "COALESCE(json_extract(evidence, '$.sprint_id'), 12) = ?",
                sprint_id)
        for column, value, op in (
                ("created_at", created_from, ">="),
                ("created_at", created_to, "<"),
                ("updated_at", updated_from, ">="),
                ("updated_at", updated_to, "<")):
            if value:
                add(f"{column} {op} {ph}", value)
        if sla_overdue_before:
            submitted_expr = ("COALESCE(draft->>'submitted_at', updated_at)"
                              if pg else
                              "COALESCE(json_extract(draft, '$.submitted_at'), updated_at)")
            add(f"status = 'awaiting_review' AND {submitted_expr} < {ph}",
                sla_overdue_before)
        if has_blocker:
            where.append(
                "jsonb_array_length(COALESCE("
                "evidence->'analysis'->'blockers', '[]'::jsonb)) > 0" if pg else
                "json_array_length(COALESCE(json_extract(evidence, "
                "'$.analysis.blockers'), '[]')) > 0")
        if has_overdue:
            where.append(
                "jsonb_array_length(COALESCE("
                "evidence->'analysis'->'overdue', '[]'::jsonb)) > 0" if pg else
                "json_array_length(COALESCE(json_extract(evidence, "
                "'$.analysis.overdue'), '[]')) > 0")
        if missing_evidence:
            where.append(
                "jsonb_array_length(COALESCE(evidence->'missing', "
                "'[]'::jsonb)) > 0" if pg else
                "json_array_length(COALESCE(json_extract(evidence, "
                "'$.missing'), '[]')) > 0")
        if freshness_changed:
            where.append(
                "COALESCE((draft->>'freshness_changed')::boolean, false)"
                if pg else
                "COALESCE(json_extract(draft, '$.freshness_changed'), 0) = 1")
        return " AND ".join(where), params

    _SORTS = {
        # Hàng chờ PM: chờ duyệt nổi đầu, trong nhóm mới nhất trước.
        "priority": ("CASE status WHEN 'awaiting_review' THEN 0 "
                     "WHEN 'draft' THEN 1 WHEN 'rejected' THEN 2 "
                     "WHEN 'approved' THEN 3 ELSE 4 END, "
                     "created_at DESC, id DESC"),
        # Bản chờ duyệt lâu nhất (updated_at cũ nhất) xử lý trước.
        "waiting_longest": ("CASE status WHEN 'awaiting_review' THEN 0 "
                            "ELSE 1 END, "
                            "COALESCE(json_extract(draft, '$.submitted_at'), updated_at) ASC, id ASC"),
        "newest": "created_at DESC, id DESC",
        "oldest": "created_at ASC, id ASC",
        "updated_newest": "updated_at DESC, id DESC",
    }

    def query_reports(self, project_ids: list[str], *, status=None,
                      q=None, assignee=None, reviewer=None, queue_user=None, sla_overdue_before=None,
                      project_id=None, sprint_id=None, creator=None,
                      created_from=None, created_to=None,
                      updated_from=None, updated_to=None,
                      has_blocker=False, has_overdue=False,
                      missing_evidence=False, freshness_changed=False,
                      sort: str = "newest",
                      page: int = 1,
                      page_size: int = 20) -> tuple[list[dict], int]:
        """Danh sách lọc/tìm/sắp xếp/phân trang phía server.

        Chỉ trả một trang (mặc định 20) kèm tổng số khớp bộ lọc;
        không tải toàn bộ kho về giao diện.
        """
        if not project_ids:
            return [], 0
        offset = (page - 1) * page_size
        order = self._SORTS.get(sort, self._SORTS["newest"])
        if self.backend == "postgresql" and sort == "waiting_longest":
            order = ("CASE status WHEN 'awaiting_review' THEN 0 ELSE 1 END, "
                     "COALESCE(draft->>'submitted_at', updated_at) ASC, id ASC")
        clause, params = self._report_where(
            project_ids, status=status, q=q, assignee=assignee,
            reviewer=reviewer, queue_user=queue_user,
            sla_overdue_before=sla_overdue_before, project_id=project_id,
            sprint_id=sprint_id, creator=creator,
            created_from=created_from, created_to=created_to,
            updated_from=updated_from, updated_to=updated_to,
            has_blocker=has_blocker, has_overdue=has_overdue,
            missing_evidence=missing_evidence,
            freshness_changed=freshness_changed)
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT COUNT(*) FROM reports WHERE {clause}", params)
                    total = int(cur.fetchone()[0])
                    cur.execute(
                        "SELECT id, project_id, status, reviewer, "
                        "reject_reason, draft, evidence, trace, "
                        f"created_at, updated_at FROM reports WHERE {clause} "
                        f"ORDER BY {order} LIMIT %s OFFSET %s",
                        (*params, page_size, offset),
                    )
                    rows = cur.fetchall()
                    cols = [d[0] for d in cur.description]
            return [self._row_to_report(dict(zip(cols, r))) for r in rows], total
        with self._conn() as c:
            total = int(c.execute(
                f"SELECT COUNT(*) FROM reports WHERE {clause}", params
            ).fetchone()[0])
            rows = c.execute(
                f"SELECT * FROM reports WHERE {clause} "
                f"ORDER BY {order} LIMIT ? OFFSET ?",
                (*params, page_size, offset),
            ).fetchall()
        return [self._row_to_report(r) for r in rows], total

    def report_facets(self, project_ids: list[str], **filters) -> dict:
        """Đếm theo trạng thái với mọi lọc khác giữ nguyên.

        PM nhìn thấy hàng chờ còn bao nhiêu bản mỗi trạng thái trước
        khi bấm lọc, thay vì đoán. Stakeholder được ép status=sent ở
        tầng API trước khi gọi nên facet không lộ bản chưa gửi.
        """
        counts = {name: 0 for name in
                  ("draft", "awaiting_review", "approved", "rejected", "sent")}
        if not project_ids:
            return counts
        filters.pop("status", None)
        clause, params = self._report_where(project_ids, **filters)
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT status, COUNT(*) FROM reports "
                        f"WHERE {clause} GROUP BY status", params)
                    rows = cur.fetchall()
        else:
            with self._conn() as c:
                rows = c.execute(
                    f"SELECT status, COUNT(*) FROM reports "
                    f"WHERE {clause} GROUP BY status", params).fetchall()
        for name, count in rows:
            if name in counts:
                counts[name] = int(count)
        return counts

    def list_reports(self, project_ids: list[str], limit: int = 50) -> list[dict]:
        """Tương thích cũ: một trang đầu, tối đa ``limit`` bản."""
        reports, _total = self.query_reports(
            project_ids, page=1, page_size=limit)
        return reports

    def add_comment(self, report_id: str, author: str, role: str,
                    body: str) -> dict:
        comment = {"report_id": report_id, "author": author, "role": role,
                   "body": redact(body), "at": _now()}
        # Patch 12: có DATA_ENCRYPTION_KEY thì bình luận lưu dạng
        # AES-GCM gắn với báo cáo; chưa đặt khóa giữ tương thích cũ.
        stored_body = comment["body"]
        if os.getenv("DATA_ENCRYPTION_KEY", "").strip():
            stored_body = encrypt_text(
                stored_body, associated_data=f"comment:{report_id}")
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO report_comments(report_id, author, role, "
                        "body, at) VALUES (%s,%s,%s,%s,%s) RETURNING id",
                        (report_id, author, role, stored_body, comment["at"]))
                    comment["id"] = cur.fetchone()[0]
                conn.commit()
            return comment
        with self._conn() as c:
            cur = c.execute(
                "INSERT INTO report_comments(report_id, author, role, body, at) "
                "VALUES (?,?,?,?,?)",
                (report_id, author, role, stored_body, comment["at"]))
            comment["id"] = cur.lastrowid
        return comment

    def list_comments(self, report_id: str) -> list[dict]:
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT id, report_id, author, role, body, at "
                        "FROM report_comments WHERE report_id=%s ORDER BY id",
                        (report_id,))
                    rows = cur.fetchall()
                    cols = [d[0] for d in cur.description]
            items = [dict(zip(cols, r)) for r in rows]
        else:
            with self._conn() as c:
                rows = c.execute(
                    "SELECT id, report_id, author, role, body, at "
                    "FROM report_comments WHERE report_id=? ORDER BY id",
                    (report_id,)).fetchall()
            items = [dict(r) for r in rows]
        for item in items:
            if str(item.get("body") or "").startswith("enc:v1:"):
                item["body"] = decrypt_text(
                    item["body"],
                    associated_data=f"comment:{report_id}")
        return items

    def previous_report(self, report: dict) -> dict | None:
        """Báo cáo kỳ trước cùng project/sprint, tạo trước bản này."""
        sprint_id = int((report.get("evidence") or {}).get("sprint_id") or 12)
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT id, project_id, status, reviewer, "
                        "reject_reason, draft, evidence, trace, created_at, "
                        "updated_at FROM reports WHERE project_id=%s "
                        "AND id<>%s AND created_at<%s AND status IN ('approved','sent') AND "
                        "COALESCE((evidence->>'sprint_id')::int, 12)=%s "
                        "ORDER BY created_at DESC, id DESC LIMIT 1",
                        (report["project_id"], report["id"],
                         report["created_at"], sprint_id))
                    row = cur.fetchone()
                    if row is None:
                        return None
                    cols = [d[0] for d in cur.description]
            return self._row_to_report(dict(zip(cols, row)))
        with self._conn() as c:
            row = c.execute(
                "SELECT * FROM reports WHERE project_id=? AND id<>? "
                "AND created_at<? AND status IN ('approved','sent') AND "
                "COALESCE(json_extract(evidence, '$.sprint_id'), 12)=? "
                "ORDER BY created_at DESC, id DESC LIMIT 1",
                (report["project_id"], report["id"], report["created_at"],
                 sprint_id)).fetchone()
        return self._row_to_report(row) if row else None

    def get_schedule(self, project_id: str) -> dict | None:
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT project_id, enabled, weekday, time_text, "
                        "sprint_id, next_run_at, updated_by, updated_at, "
                        "last_run_at, last_status, last_error, "
                        "last_report_id "
                        "FROM report_schedules WHERE project_id=%s",
                        (project_id,))
                    row = cur.fetchone()
                    if row is None:
                        return None
                    cols = [d[0] for d in cur.description]
            result = dict(zip(cols, row))
        else:
            with self._conn() as c:
                row = c.execute(
                    "SELECT * FROM report_schedules WHERE project_id=?",
                    (project_id,)).fetchone()
            if row is None:
                return None
            result = dict(row)
        result["enabled"] = bool(result["enabled"])
        return result

    def save_schedule(self, schedule: dict) -> dict:
        values = (schedule["project_id"], int(schedule["enabled"]),
                  schedule["weekday"], schedule["time_text"],
                  schedule["sprint_id"], schedule["next_run_at"],
                  schedule["updated_by"], _now())
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO report_schedules(project_id, enabled, "
                        "weekday, time_text, sprint_id, next_run_at, "
                        "updated_by, updated_at) VALUES "
                        "(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (project_id) "
                        "DO UPDATE SET enabled=EXCLUDED.enabled, "
                        "weekday=EXCLUDED.weekday, "
                        "time_text=EXCLUDED.time_text, "
                        "sprint_id=EXCLUDED.sprint_id, "
                        "next_run_at=EXCLUDED.next_run_at, "
                        "updated_by=EXCLUDED.updated_by, "
                        "updated_at=EXCLUDED.updated_at", values)
                conn.commit()
        else:
            with self._conn() as c:
                c.execute(
                    "INSERT INTO report_schedules(project_id, enabled, "
                    "weekday, time_text, sprint_id, next_run_at, "
                    "updated_by, updated_at) VALUES (?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(project_id) DO UPDATE SET "
                    "enabled=excluded.enabled, weekday=excluded.weekday, "
                    "time_text=excluded.time_text, "
                    "sprint_id=excluded.sprint_id, "
                    "next_run_at=excluded.next_run_at, "
                    "updated_by=excluded.updated_by, "
                    "updated_at=excluded.updated_at", values)
        return self.get_schedule(schedule["project_id"])

    def claim_due_schedule(self, project_id: str, now_iso: str,
                           next_run_at: str) -> dict | None:
        """Giành một lượt chạy lịch đến hạn; hai tiến trình chỉ một thắng."""
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE report_schedules SET next_run_at=%s, "
                        "last_run_at=%s, last_status='running', "
                        "last_error=NULL "
                        "WHERE project_id=%s AND enabled=1 AND next_run_at<=%s",
                        (next_run_at, now_iso, project_id, now_iso))
                    changed = cur.rowcount
                conn.commit()
            return self.get_schedule(project_id) if changed == 1 else None
        with self._conn() as c:
            cur = c.execute(
                "UPDATE report_schedules SET next_run_at=?, "
                "last_run_at=?, last_status='running', last_error=NULL "
                "WHERE project_id=? AND enabled=1 AND next_run_at<=?",
                (next_run_at, now_iso, project_id, now_iso))
            changed = cur.rowcount
        return self.get_schedule(project_id) if changed == 1 else None


    def record_schedule_result(self, project_id: str, status: str,
                               error: str | None = None,
                               report_id: str | None = None) -> dict | None:
        """Patch 05: ghi kết quả lượt lịch gần nhất (thành công/lỗi đã
        che bí mật) để giao diện hiện lần chạy gần, kế tiếp và lỗi."""
        values = (status, redact(error) if error else None,
                  report_id, project_id)
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE report_schedules SET last_status=%s, "
                        "last_error=%s, last_report_id=%s "
                        "WHERE project_id=%s", values)
                conn.commit()
        else:
            with self._conn() as c:
                c.execute(
                    "UPDATE report_schedules SET last_status=?, "
                    "last_error=?, last_report_id=? WHERE project_id=?",
                    values)
        return self.get_schedule(project_id)

    def audit(self, report_id: str | None, action: str, actor: str,
              detail: str = "", *, project_id: str | None = None,
              result: str | None = None, request_id: str | None = None,
              target_type: str | None = None,
              target_id: str | None = None,
              metadata: dict | None = None, before=None, after=None,
              reason: str | None = None,
              duration_ms: float | None = None) -> None:
        """Ghi nhật ký nghiệp vụ toàn hệ thống (Patch 07).

        report_id có thể None cho sự kiện không gắn báo cáo (đăng
        nhập, cấp quyền, xuất file, triển khai...). Chi tiết luôn
        qua redact() trước khi lưu nên bí mật không vào nhật ký.
        """
        if project_id is None:
            match = re.search(r"project=([A-Z]+)", detail or "")
            project_id = match.group(1) if match else None
        if project_id is None and report_id:
            try:
                found = self.get(report_id)
            except Exception:
                found = None
            if found:
                project_id = found.get("project_id")
        if result is None:
            result = ("blocked" if "blocked" in action or
                      action.endswith(("_denied", "_failed", "_locked"))
                      else "success")
        if request_id is None:
            request_id = request_id_var.get()
        if target_type is None and report_id:
            target_type, target_id = "report", report_id
        at = _now()
        meta = dict(metadata or {})
        meta.setdefault("client_ip", client_ip_var.get())
        meta.setdefault("user_agent", user_agent_var.get())
        if duration_ms is None and request_started_var.get() is not None:
            duration_ms = round(
                (time.monotonic() - request_started_var.get()) * 1000, 1)
        meta.setdefault("duration_ms", duration_ms)
        if reason is None and result in ("blocked", "failed"):
            reason = detail
        meta.setdefault("reason", redact(reason) if reason else None)
        meta.setdefault("before", redact(before))
        meta.setdefault("after", redact(after))
        meta = {k: v for k, v in redact(meta).items() if v is not None}
        entry = {"report_id": report_id, "action": action,
                 "actor": actor, "detail": redact(detail), "at": at,
                 "project_id": project_id, "result": result,
                 "request_id": request_id, "target_type": target_type,
                 "target_id": target_id,
                 "metadata": json.dumps(meta, ensure_ascii=False,
                                        sort_keys=True)}
        # Patch 12: chuỗi băm — mỗi dòng gắn băm dòng trước; sửa/xóa/
        # đổi thứ tự bị phát hiện khi kiểm chứng. Trigger chặn sửa/xóa
        # ở tầng kho; khóa tư vấn (Postgres) tránh hai dòng cùng prev.
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT pg_advisory_xact_lock(81112)")
                    cur.execute(
                        "SELECT entry_hash FROM audit_log WHERE "
                        "entry_hash IS NOT NULL ORDER BY id DESC LIMIT 1")
                    row = cur.fetchone()
                    prev_hash = row[0] if row and row[0] else GENESIS_HASH
                    entry_hash = compute_entry_hash(entry, prev_hash)
                    cur.execute(
                        "INSERT INTO audit_log(report_id, action, actor, "
                        "detail, at, project_id, result, request_id, "
                        "target_type, target_id, metadata, prev_hash, "
                        "entry_hash) VALUES "
                        "(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                        (*entry.values(), prev_hash, entry_hash))
                conn.commit()
            return
        with self._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute(
                "SELECT entry_hash FROM audit_log WHERE entry_hash "
                "IS NOT NULL ORDER BY id DESC LIMIT 1").fetchone()
            prev_hash = row[0] if row and row[0] else GENESIS_HASH
            entry_hash = compute_entry_hash(entry, prev_hash)
            c.execute(
                "INSERT INTO audit_log(report_id, action, actor, detail, "
                "at, project_id, result, request_id, target_type, "
                "target_id, metadata, prev_hash, entry_hash) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (*entry.values(), prev_hash, entry_hash))

    def audit_entries(self, report_id: str) -> list[dict]:
        cols = ("id, report_id, action, actor, detail, at, project_id, "
                "result, request_id, target_type, target_id, metadata, "
                "prev_hash, "
                "entry_hash")
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT {cols} FROM audit_log "
                        "WHERE report_id=%s ORDER BY id", (report_id,))
                    rows = cur.fetchall()
                    names = [d[0] for d in cur.description]
            return [self._audit_row(dict(zip(names, r))) for r in rows]
        with self._conn() as c:
            rows = c.execute(
                f"SELECT {cols} FROM audit_log WHERE report_id=? "
                "ORDER BY id", (report_id,)).fetchall()
        return [self._audit_row(dict(r)) for r in rows]

    def query_audit(self, *, actor=None, action=None, project_id=None,
                    result=None, q=None, created_from=None,
                    created_to=None, page=1, page_size=50,
                    visible_projects=None, visible_actor=None):
        """Nhật ký toàn hệ thống lọc phía máy chủ, mới nhất trước."""
        pg = self.backend == "postgresql"
        ph = "%s" if pg else "?"
        where, params = ["1=1"], []
        for column, value, op in (
                ("actor", actor, "="), ("action", action, "="),
                ("project_id", project_id, "="), ("result", result, "="),
                ("at", created_from, ">="), ("at", created_to, "<")):
            if value:
                where.append(f"{column} {op} {ph}")
                params.append(value)
        if q:
            like = "ILIKE" if pg else "LIKE"
            escaped = q.replace("\\", "\\\\").replace(
                "%", "\\%").replace("_", "\\_")
            where.append(
                f"(COALESCE(report_id,'') {like} {ph} ESCAPE '\\' OR "
                f"COALESCE(detail,'') {like} {ph} ESCAPE '\\' OR "
                f"COALESCE(request_id,'') {like} {ph} ESCAPE '\\' OR "
                f"COALESCE(target_id,'') {like} {ph} ESCAPE '\\' OR "
                f"COALESCE(metadata,'') {like} {ph} ESCAPE '\\')")
            params.extend([f"%{escaped}%"] * 5)
        if visible_projects is not None:
            # PM chỉ thấy nhật ký project mình + hành động của mình.
            if visible_projects:
                marks = ",".join([ph] * len(visible_projects))
                where.append(
                    f"(project_id IN ({marks}) OR actor = {ph})")
                params.extend([*visible_projects, visible_actor])
            else:
                where.append(f"actor = {ph}")
                params.append(visible_actor)
        clause = " AND ".join(where)
        cols = ("id, report_id, action, actor, detail, at, project_id, "
                "result, request_id, target_type, target_id, metadata, "
                "prev_hash, "
                "entry_hash")
        offset = (page - 1) * page_size
        if pg:
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT COUNT(*) FROM audit_log WHERE {clause}",
                        params)
                    total = int(cur.fetchone()[0])
                    cur.execute(
                        f"SELECT {cols} FROM audit_log WHERE {clause} "
                        "ORDER BY at DESC, id DESC LIMIT %s OFFSET %s",
                        (*params, page_size, offset))
                    rows = cur.fetchall()
                    names = [d[0] for d in cur.description]
            return [self._audit_row(dict(zip(names, r))) for r in rows], total
        with self._conn() as c:
            total = int(c.execute(
                f"SELECT COUNT(*) FROM audit_log WHERE {clause}",
                params).fetchone()[0])
            rows = c.execute(
                f"SELECT {cols} FROM audit_log WHERE {clause} "
                "ORDER BY at DESC, id DESC LIMIT ? OFFSET ?",
                (*params, page_size, offset)).fetchall()
        return [self._audit_row(dict(r)) for r in rows], total

    def verify_audit_chain(self, limit: int = 10000) -> dict:
        """Patch 12: kiểm chuỗi băm nhật ký (dòng cũ chưa có băm bỏ qua)."""
        cols = ("id, report_id, action, actor, detail, at, project_id, "
                "result, request_id, target_type, target_id, metadata, "
                "prev_hash, "
                "entry_hash")
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT {cols} FROM audit_log WHERE entry_hash "
                        "IS NOT NULL ORDER BY id LIMIT %s", (limit,))
                    rows = cur.fetchall()
                    names = [d[0] for d in cur.description]
            entries = [dict(zip(names, r)) for r in rows]
        else:
            with self._conn() as c:
                rows = c.execute(
                    f"SELECT {cols} FROM audit_log WHERE entry_hash "
                    "IS NOT NULL ORDER BY id LIMIT ?", (limit,)).fetchall()
            entries = [dict(r) for r in rows]
        # id tự tăng không nằm trong nội dung băm lúc ghi.
        result = verify_audit_chain_detailed(
            [{k: v for k, v in e.items() if k != "id"} for e in entries])
        result["append_only"] = True
        result["note"] = ("Chuỗi băm phát hiện sửa/xóa/đổi thứ tự; "
                          "trigger kho chặn sửa/xóa trực tiếp.")
        return result


    @staticmethod
    def _audit_row(row: dict) -> dict:
        raw = row.get("metadata")
        if isinstance(raw, str) and raw:
            try:
                row["metadata"] = json.loads(raw)
            except ValueError:
                row["metadata"] = {"raw": redact(raw)}
        elif raw is None:
            row["metadata"] = {}
        return row

    def record_system_event(self, event: str, message: str = "", *,
                            level: str = "info", component: str = "api",
                            actor: str | None = None,
                            project_id: str | None = None,
                            status_code: int | None = None,
                            duration_ms: float | None = None,
                            metadata: dict | None = None) -> None:
        """Nhật ký hệ thống chi tiết, nối audit bằng request_id."""
        meta = dict(metadata or {})
        meta.setdefault("client_ip", client_ip_var.get())
        meta.setdefault("user_agent", user_agent_var.get())
        values = (_now(), level, event, component, redact(message), actor,
                  project_id, request_id_var.get(), status_code,
                  duration_ms,
                  json.dumps(redact(meta), ensure_ascii=False,
                             sort_keys=True))
        cols = ("at, level, event, component, message, actor, project_id, "
                "request_id, status_code, duration_ms, metadata")
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"INSERT INTO system_events({cols}) VALUES "
                        "(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", values)
                conn.commit()
        else:
            with self._conn() as c:
                c.execute(
                    f"INSERT INTO system_events({cols}) VALUES "
                    "(?,?,?,?,?,?,?,?,?,?,?)", values)

    @staticmethod
    def _scope_clause(ph, projects=None, actor=None):
        """Phạm vi giám sát: admin toàn hệ thống; PM project mình + việc của mình."""
        if projects is None:
            return "1=1", []
        projects = [p for p in projects if p in ("ALPHA", "BETA", "GAMMA")]
        parts, params = [], []
        if projects:
            parts.append(
                f"project_id IN ({','.join([ph] * len(projects))})")
            params.extend(projects)
        if actor:
            parts.append(f"actor={ph}")
            params.append(actor)
        return ("(" + " OR ".join(parts) + ")" if parts else "1=0"), params

    def query_system_events(self, *, level=None, q=None, limit=50,
                            projects=None, actor=None):
        pg = self.backend == "postgresql"
        ph = "%s" if pg else "?"
        scope, scope_params = self._scope_clause(ph, projects, actor)
        where, params = [scope], list(scope_params)
        if level:
            where.append(f"level={ph}")
            params.append(level)
        if q:
            like = "ILIKE" if pg else "LIKE"
            where.append(f"(event {like} {ph} OR message {like} {ph} "
                         f"OR request_id {like} {ph})")
            params.extend([f"%{q}%"] * 3)
        cols = ("id, at, level, event, component, message, actor, "
                "project_id, request_id, status_code, duration_ms, metadata")
        sql = (f"SELECT {cols} FROM system_events WHERE "
               f"{' AND '.join(where)} ORDER BY at DESC, id DESC "
               f"LIMIT {ph}")
        if pg:
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(sql, (*params, limit))
                    rows = cur.fetchall()
                    names = [d[0] for d in cur.description]
            out = [dict(zip(names, r)) for r in rows]
        else:
            with self._conn() as c:
                out = [dict(r) for r in c.execute(sql, (*params, limit))]
        for row in out:
            self._audit_row(row)
        return out

    def record_ai_usage(self, feature: str, *, model=None, actor=None,
                        project_id=None, status="success", error_type=None,
                        prompt_tokens=None, completion_tokens=None,
                        estimated_cost_usd=None, latency_ms=None,
                        citation_count=None, answer_found=None,
                        metadata=None) -> None:
        total = None
        if prompt_tokens is not None or completion_tokens is not None:
            total = int(prompt_tokens or 0) + int(completion_tokens or 0)
        values = (_now(), feature, model, actor, project_id,
                  request_id_var.get(), status, error_type, prompt_tokens,
                  completion_tokens, total, estimated_cost_usd, latency_ms,
                  citation_count,
                  None if answer_found is None else int(bool(answer_found)),
                  json.dumps(redact(metadata or {}), ensure_ascii=False,
                             sort_keys=True))
        cols = ("at, feature, model, actor, project_id, request_id, status, "
                "error_type, prompt_tokens, completion_tokens, total_tokens, "
                "estimated_cost_usd, latency_ms, citation_count, "
                "answer_found, metadata")
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(f"INSERT INTO ai_usage_events({cols}) "
                                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,"
                                "%s,%s,%s,%s,%s)", values)
                conn.commit()
        else:
            with self._conn() as c:
                c.execute(f"INSERT INTO ai_usage_events({cols}) VALUES "
                          "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", values)

    def observability_summary(self, since_iso: str, *, projects=None,
                              actor=None) -> dict:
        """Tổng hợp AI + sự cố bằng SQL aggregate, không tải toàn bảng.

        PM chỉ tổng hợp project thuộc quyền và sự kiện của chính mình;
        quản trị (projects=None) xem toàn hệ thống.
        """
        pg = self.backend == "postgresql"
        ph = "%s" if pg else "?"
        scope, scope_params = self._scope_clause(ph, projects, actor)
        ai_sql = f"""SELECT COUNT(*),
            SUM(CASE WHEN status<>'success' THEN 1 ELSE 0 END),
            COALESCE(SUM(prompt_tokens),0),
            COALESCE(SUM(completion_tokens),0),
            COALESCE(SUM(total_tokens),0),
            COALESCE(SUM(estimated_cost_usd),0),
            SUM(CASE WHEN answer_found=1 AND COALESCE(citation_count,0)>0
                     THEN 1 ELSE 0 END),
            SUM(CASE WHEN answer_found=0 OR COALESCE(citation_count,0)=0
                     THEN 1 ELSE 0 END),
            AVG(latency_ms), MAX(latency_ms)
            FROM ai_usage_events WHERE at>={ph} AND {scope}"""
        feature_sql = f"""SELECT feature, COUNT(*),
            SUM(CASE WHEN status<>'success' THEN 1 ELSE 0 END),
            COALESCE(SUM(total_tokens),0),
            COALESCE(SUM(estimated_cost_usd),0), AVG(latency_ms)
            FROM ai_usage_events WHERE at>={ph} AND {scope}
            GROUP BY feature ORDER BY COUNT(*) DESC"""
        event_sql = f"""SELECT level, COUNT(*) FROM system_events
            WHERE at>={ph} AND {scope} GROUP BY level"""
        latency_sql = (f"SELECT latency_ms FROM ai_usage_events "
                       f"WHERE at>={ph} AND {scope} "
                       "AND latency_ms IS NOT NULL ORDER BY latency_ms")
        if pg:
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(ai_sql, (since_iso, *scope_params))
                    ai = cur.fetchone()
                    cur.execute(feature_sql, (since_iso, *scope_params))
                    feats = cur.fetchall()
                    cur.execute(event_sql, (since_iso, *scope_params))
                    events = cur.fetchall()
                    cur.execute(latency_sql, (since_iso, *scope_params))
                    lat = [r[0] for r in cur.fetchall()]
        else:
            with self._conn() as c:
                ai = c.execute(ai_sql, (since_iso, *scope_params)).fetchone()
                feats = c.execute(feature_sql, (since_iso, *scope_params)).fetchall()
                events = c.execute(event_sql, (since_iso, *scope_params)).fetchall()
                lat = [r[0] for r in c.execute(latency_sql, (since_iso, *scope_params))]
        ai = tuple(ai or (0,) * 10)
        calls = int(ai[0] or 0)
        cited = int(ai[6] or 0)
        no_cite = int(ai[7] or 0)
        p95 = None
        if lat:
            p95 = round(float(lat[min(len(lat)-1, int(len(lat)*0.95))]), 1)
        levels = {str(k): int(v) for k, v in events}
        return {
            "ai": {"calls": calls, "errors": int(ai[1] or 0),
                   "error_rate": round((ai[1] or 0)/calls, 4) if calls else 0,
                   "prompt_tokens": int(ai[2] or 0),
                   "completion_tokens": int(ai[3] or 0),
                   "total_tokens": int(ai[4] or 0),
                   "estimated_cost_usd": round(float(ai[5] or 0), 6),
                   "citation_answers": cited,
                   "no_citation_answers": no_cite,
                   "no_citation_rate": round(no_cite/calls, 4) if calls else 0,
                   "avg_latency_ms": round(float(ai[8]), 1) if ai[8] is not None else None,
                   "p95_latency_ms": p95,
                   "max_latency_ms": round(float(ai[9]), 1) if ai[9] is not None else None,
                   "by_feature": [
                       {"feature": f[0], "calls": int(f[1]),
                        "errors": int(f[2] or 0),
                        "total_tokens": int(f[3] or 0),
                        "estimated_cost_usd": round(float(f[4] or 0), 6),
                        "avg_latency_ms": round(float(f[5]), 1) if f[5] is not None else None}
                       for f in feats]},
            "system_events": {"total": sum(levels.values()),
                              "errors": levels.get("error", 0),
                              "warnings": levels.get("warning", 0),
                              "by_level": levels,
                              "recent": self.query_system_events(limit=20, projects=projects, actor=actor)},
        }

    def audit_counts(self, since_iso: str | None = None, *,
                     projects=None, actor=None) -> dict:
        """Patch 14: đếm nhật ký theo kết quả/hành động cho cảnh báo."""
        counts = {"success": 0, "blocked": 0, "failed": 0,
                  "login_failed": 0, "access_denied": 0, "total": 0}
        pg = self.backend == "postgresql"
        ph = "%s" if pg else "?"
        scope, scope_params = self._scope_clause(ph, projects, actor)
        clauses = [scope]
        params_list = list(scope_params)
        if since_iso:
            clauses.append(f"at >= {ph}")
            params_list.append(since_iso)
        where = "WHERE " + " AND ".join(clauses)
        params = tuple(params_list)
        queries = (
            f"SELECT result, COUNT(*) FROM audit_log {where} "
            "GROUP BY result",
            f"SELECT action, COUNT(*) FROM audit_log {where} "
            "GROUP BY action")
        rows = []
        if pg:
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    for query in queries:
                        cur.execute(query, params)
                        rows.append(cur.fetchall())
        else:
            with self._conn() as c:
                for query in queries:
                    rows.append(c.execute(query, params).fetchall())
        for key, count in rows[0]:
            if key in counts:
                counts[key] = int(count)
            counts["total"] += int(count)
        for key, count in rows[1]:
            if key in ("login_failed", "access_denied"):
                counts[key] = int(count)
        return counts

    def mfa_last_counter(self, username: str) -> int | None:
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT last_counter FROM auth_mfa_counters "
                        "WHERE username=%s", (username,))
                    row = cur.fetchone()
            return int(row[0]) if row else None
        with self._conn() as c:
            row = c.execute(
                "SELECT last_counter FROM auth_mfa_counters "
                "WHERE username=?", (username,)).fetchone()
        return int(row[0]) if row else None

    def save_mfa_counter(self, username: str, counter: int) -> None:
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO auth_mfa_counters VALUES (%s,%s,%s) "
                        "ON CONFLICT (username) DO UPDATE SET "
                        "last_counter=EXCLUDED.last_counter, "
                        "updated_at=EXCLUDED.updated_at",
                        (username, counter, _now()))
                conn.commit()
            return
        with self._conn() as c:
            c.execute(
                "INSERT OR REPLACE INTO auth_mfa_counters VALUES (?,?,?)",
                (username, counter, _now()))

    # --- Patch 07: quản trị quyền runtime (đè cấu hình nền) ---
    # AUTH_USERS_JSON/demo vẫn là nền (mật khẩu + quyền gốc); bảng
    # user_overrides lưu thay đổi của quản trị và áp dụng ngay ở mọi
    # yêu cầu, kể cả sau khởi động lại, vì kho là nguồn sự thật.

    def get_user_override(self, username: str) -> dict | None:
        cols = ("username, role, projects, disabled, reason, "
                "updated_by, updated_at")
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT {cols} FROM user_overrides "
                        "WHERE username=%s", (username,))
                    row = cur.fetchone()
                    names = [d[0] for d in cur.description] if row else []
            data = dict(zip(names, row)) if row else None
        else:
            with self._conn() as c:
                row = c.execute(
                    f"SELECT {cols} FROM user_overrides WHERE username=?",
                    (username,)).fetchone()
            data = dict(row) if row else None
        if data is not None:
            data["projects"] = json.loads(data["projects"] or "[]")
            data["disabled"] = bool(data["disabled"])
        return data

    def list_user_overrides(self) -> dict[str, dict]:
        cols = ("username, role, projects, disabled, reason, "
                "updated_by, updated_at")
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(f"SELECT {cols} FROM user_overrides")
                    rows = cur.fetchall()
                    names = [d[0] for d in cur.description]
            items = [dict(zip(names, r)) for r in rows]
        else:
            with self._conn() as c:
                rows = c.execute(
                    f"SELECT {cols} FROM user_overrides").fetchall()
            items = [dict(r) for r in rows]
        out = {}
        for data in items:
            data["projects"] = json.loads(data["projects"] or "[]")
            data["disabled"] = bool(data["disabled"])
            out[data["username"]] = data
        return out

    def save_user_override(self, username: str, *, role: str,
                           projects: list[str], disabled: bool,
                           reason: str, updated_by: str) -> dict:
        values = (username, role, json.dumps(projects),
                  int(disabled), redact(reason), updated_by, _now())
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO user_overrides VALUES "
                        "(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (username) "
                        "DO UPDATE SET role=EXCLUDED.role, "
                        "projects=EXCLUDED.projects, "
                        "disabled=EXCLUDED.disabled, "
                        "reason=EXCLUDED.reason, "
                        "updated_by=EXCLUDED.updated_by, "
                        "updated_at=EXCLUDED.updated_at", values)
                conn.commit()
        else:
            with self._conn() as c:
                c.execute(
                    "INSERT OR REPLACE INTO user_overrides "
                    "VALUES (?,?,?,?,?,?,?)", values)
        return self.get_user_override(username)

    def clear_user_override(self, username: str) -> bool:
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "DELETE FROM user_overrides WHERE username=%s",
                        (username,))
                    changed = cur.rowcount
                conn.commit()
            return changed == 1
        with self._conn() as c:
            cur = c.execute(
                "DELETE FROM user_overrides WHERE username=?", (username,))
            return cur.rowcount == 1

    def active_session_counts(self) -> dict[str, int]:
        now = _now()
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT username, COUNT(*) FROM auth_sessions "
                        "WHERE revoked_at IS NULL AND expires_at>%s "
                        "GROUP BY username", (now,))
                    rows = cur.fetchall()
        else:
            with self._conn() as c:
                rows = c.execute(
                    "SELECT username, COUNT(*) FROM auth_sessions "
                    "WHERE revoked_at IS NULL AND expires_at>? "
                    "GROUP BY username", (now,)).fetchall()
        return {row[0]: int(row[1]) for row in rows}

    def list_all_sessions(self, username: str | None = None) -> list[dict]:
        cols = ("id, username, created_at, expires_at, last_used_at, "
                "revoked_at")
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    if username:
                        cur.execute(
                            f"SELECT {cols} FROM auth_sessions "
                            "WHERE username=%s ORDER BY created_at DESC",
                            (username,))
                    else:
                        cur.execute(
                            f"SELECT {cols} FROM auth_sessions "
                            "ORDER BY created_at DESC LIMIT 200")
                    rows = cur.fetchall()
                    names = [d[0] for d in cur.description]
            return [dict(zip(names, r)) for r in rows]
        with self._conn() as c:
            if username:
                rows = c.execute(
                    f"SELECT {cols} FROM auth_sessions WHERE username=? "
                    "ORDER BY created_at DESC", (username,)).fetchall()
            else:
                rows = c.execute(
                    f"SELECT {cols} FROM auth_sessions "
                    "ORDER BY created_at DESC LIMIT 200").fetchall()
        return [dict(r) for r in rows]

    # --- Patch 08: sự kiện triển khai/sao lưu/khôi phục/quay lại ---

    def record_deployment_event(self, *, event_type: str, actor: str,
                                status: str, environment: str = "staging",
                                version: str = "", commit_sha: str = "",
                                branch: str = "", detail: str = "",
                                log_url: str = "",
                                steps: list | None = None) -> dict:
        now = _now()
        values = (event_type, environment, version, commit_sha, branch,
                  actor, status, redact(detail), log_url,
                  json.dumps(redact(steps or []), ensure_ascii=False),
                  now, now if status in ("success", "failed") else None)
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO deployment_events(event_type, "
                        "environment, version, commit_sha, branch, actor, "
                        "status, detail, log_url, steps, created_at, "
                        "finished_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,"
                        "%s,%s,%s,%s) RETURNING id", values)
                    event_id = cur.fetchone()[0]
                conn.commit()
        else:
            with self._conn() as c:
                cur = c.execute(
                    "INSERT INTO deployment_events(event_type, "
                    "environment, version, commit_sha, branch, actor, "
                    "status, detail, log_url, steps, created_at, "
                    "finished_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    values)
                event_id = cur.lastrowid
        return self.get_deployment_event(event_id)

    def get_deployment_event(self, event_id) -> dict | None:
        cols = ("id, event_type, environment, version, commit_sha, "
                "branch, actor, status, detail, log_url, steps, "
                "created_at, finished_at")
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT {cols} FROM deployment_events "
                        "WHERE id=%s", (event_id,))
                    row = cur.fetchone()
                    names = [d[0] for d in cur.description] if row else []
            data = dict(zip(names, row)) if row else None
        else:
            with self._conn() as c:
                row = c.execute(
                    f"SELECT {cols} FROM deployment_events WHERE id=?",
                    (event_id,)).fetchone()
            data = dict(row) if row else None
        if data is not None:
            data["steps"] = json.loads(data["steps"] or "[]")
        return data

    def list_deployment_events(self, limit: int = 50) -> list[dict]:
        cols = ("id, event_type, environment, version, commit_sha, "
                "branch, actor, status, detail, log_url, steps, "
                "created_at, finished_at")
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT {cols} FROM deployment_events "
                        "ORDER BY id DESC LIMIT %s", (limit,))
                    rows = cur.fetchall()
                    names = [d[0] for d in cur.description]
            items = [dict(zip(names, r)) for r in rows]
        else:
            with self._conn() as c:
                rows = c.execute(
                    f"SELECT {cols} FROM deployment_events "
                    "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            items = [dict(r) for r in rows]
        for data in items:
            data["steps"] = json.loads(data["steps"] or "[]")
        return items

    def backup_snapshot(self) -> dict:
        """Ảnh chụp logic các bảng nghiệp vụ để sao lưu/khôi phục thử.

        Không chứa mật khẩu/băm mã làm mới: chỉ báo cáo, nhật ký,
        bình luận, lịch, quyền runtime và sự kiện triển khai. Khôi
        phục thử nạp vào kho tạm rồi đếm, không ghi đè kho đang chạy.
        """
        tables = {}
        names = ("reports", "audit_log", "report_comments",
                 "report_schedules", "user_overrides",
                 "deployment_events")
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    for name in names:
                        cur.execute(f"SELECT * FROM {name}")
                        cols = [d[0] for d in cur.description]
                        tables[name] = [dict(zip(cols, r))
                                        for r in cur.fetchall()]
        else:
            with self._conn() as c:
                for name in names:
                    rows = c.execute(f"SELECT * FROM {name}").fetchall()
                    tables[name] = [dict(r) for r in rows]
        return {"format": "ai-delivery-backup-v1", "created_at": _now(),
                "backend": self.backend, "tables": tables,
                "counts": {k: len(v) for k, v in tables.items()}}


    # --- Patch 02: phiên đăng nhập + khóa đăng nhập sai ---
    # Chỉ lưu băm SHA-256 của mã làm mới, không lưu mã chữ rõ.
    # prev_refresh_hash giữ băm mã ngay trước để phát hiện dùng lại
    # mã cũ sau xoay vòng (dấu hiệu mã bị đánh cắp -> thu hồi phiên).

    def _session_row(self, row, cols=None):
        if row is None:
            return None
        data = dict(zip(cols, row)) if cols else dict(row)
        return data

    def create_session(self, session_id: str, username: str,
                       refresh_hash: str, expires_at: str) -> dict:
        now = _now()
        values = (session_id, username, refresh_hash, None, now,
                  expires_at, now, None)
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO auth_sessions VALUES "
                        "(%s,%s,%s,%s,%s,%s,%s,%s)", values)
                conn.commit()
        else:
            with self._conn() as c:
                c.execute(
                    "INSERT INTO auth_sessions VALUES (?,?,?,?,?,?,?,?)",
                    values)
        return self.get_session(session_id)

    def get_session(self, session_id: str) -> dict | None:
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT id, username, refresh_hash, "
                        "prev_refresh_hash, created_at, expires_at, "
                        "last_used_at, revoked_at FROM auth_sessions "
                        "WHERE id=%s", (session_id,))
                    row = cur.fetchone()
                    cols = [d[0] for d in cur.description] if row else None
            return self._session_row(row, cols)
        with self._conn() as c:
            row = c.execute(
                "SELECT * FROM auth_sessions WHERE id=?",
                (session_id,)).fetchone()
        return self._session_row(row)

    def find_session_by_refresh_hash(self, refresh_hash: str) -> dict | None:
        """Tìm phiên theo băm mã làm mới hiện tại hoặc mã ngay trước."""
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT id, username, refresh_hash, "
                        "prev_refresh_hash, created_at, expires_at, "
                        "last_used_at, revoked_at FROM auth_sessions "
                        "WHERE refresh_hash=%s OR prev_refresh_hash=%s",
                        (refresh_hash, refresh_hash))
                    row = cur.fetchone()
                    cols = [d[0] for d in cur.description] if row else None
            return self._session_row(row, cols)
        with self._conn() as c:
            row = c.execute(
                "SELECT * FROM auth_sessions WHERE refresh_hash=? "
                "OR prev_refresh_hash=?",
                (refresh_hash, refresh_hash)).fetchone()
        return self._session_row(row)

    def rotate_session(self, session_id: str, old_refresh_hash: str,
                       new_refresh_hash: str, expires_at: str) -> bool:
        """Xoay vòng mã làm mới: chỉ thắng khi mã cũ còn là mã hiện tại
        và phiên chưa thu hồi (hai lượt làm mới đua nhau một lượt thắng)."""
        now = _now()
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE auth_sessions SET prev_refresh_hash=%s, "
                        "refresh_hash=%s, expires_at=%s, last_used_at=%s "
                        "WHERE id=%s AND refresh_hash=%s "
                        "AND revoked_at IS NULL",
                        (old_refresh_hash, new_refresh_hash, expires_at,
                         now, session_id, old_refresh_hash))
                    changed = cur.rowcount
                conn.commit()
            return changed == 1
        with self._conn() as c:
            cur = c.execute(
                "UPDATE auth_sessions SET prev_refresh_hash=?, "
                "refresh_hash=?, expires_at=?, last_used_at=? "
                "WHERE id=? AND refresh_hash=? AND revoked_at IS NULL",
                (old_refresh_hash, new_refresh_hash, expires_at, now,
                 session_id, old_refresh_hash))
            return cur.rowcount == 1

    def touch_session(self, session_id: str) -> None:
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE auth_sessions SET last_used_at=%s "
                        "WHERE id=%s", (_now(), session_id))
                conn.commit()
            return
        with self._conn() as c:
            c.execute(
                "UPDATE auth_sessions SET last_used_at=? WHERE id=?",
                (_now(), session_id))

    def revoke_session(self, session_id: str) -> bool:
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE auth_sessions SET revoked_at=%s "
                        "WHERE id=%s AND revoked_at IS NULL",
                        (_now(), session_id))
                    changed = cur.rowcount
                conn.commit()
            return changed == 1
        with self._conn() as c:
            cur = c.execute(
                "UPDATE auth_sessions SET revoked_at=? "
                "WHERE id=? AND revoked_at IS NULL", (_now(), session_id))
            return cur.rowcount == 1

    def revoke_user_sessions(self, username: str) -> int:
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE auth_sessions SET revoked_at=%s "
                        "WHERE username=%s AND revoked_at IS NULL",
                        (_now(), username))
                    changed = cur.rowcount
                conn.commit()
            return changed
        with self._conn() as c:
            cur = c.execute(
                "UPDATE auth_sessions SET revoked_at=? "
                "WHERE username=? AND revoked_at IS NULL",
                (_now(), username))
            return cur.rowcount

    def list_sessions(self, username: str) -> list[dict]:
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT id, username, created_at, expires_at, "
                        "last_used_at, revoked_at FROM auth_sessions "
                        "WHERE username=%s AND revoked_at IS NULL "
                        "ORDER BY created_at DESC", (username,))
                    rows = cur.fetchall()
                    cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in rows]
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, username, created_at, expires_at, "
                "last_used_at, revoked_at FROM auth_sessions "
                "WHERE username=? AND revoked_at IS NULL "
                "ORDER BY created_at DESC", (username,)).fetchall()
        return [dict(r) for r in rows]

    def login_lock_until(self, attempt_key: str) -> str | None:
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT locked_until FROM auth_login_attempts "
                        "WHERE attempt_key=%s", (attempt_key,))
                    row = cur.fetchone()
            return row[0] if row else None
        with self._conn() as c:
            row = c.execute(
                "SELECT locked_until FROM auth_login_attempts "
                "WHERE attempt_key=?", (attempt_key,)).fetchone()
        return row[0] if row else None

    def record_login_failure(self, attempt_key: str, *, max_failed: int,
                             lock_seconds: int) -> str | None:
        """Ghi một lần đăng nhập sai; đủ ngưỡng thì khóa tạm, trả
        thời điểm mở khóa (ISO) hoặc None nếu chưa khóa."""
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT failed_count, locked_until FROM "
                        "auth_login_attempts WHERE attempt_key=%s",
                        (attempt_key,))
                    row = cur.fetchone()
                    failed = (row[0] if row else 0) + 1
                    locked_until = row[1] if row else None
                    if failed >= max_failed:
                        locked_until = (
                            now_dt + timedelta(seconds=lock_seconds)
                        ).isoformat()
                        failed = 0
                    cur.execute(
                        "INSERT INTO auth_login_attempts VALUES "
                        "(%s,%s,%s,%s) ON CONFLICT (attempt_key) DO UPDATE "
                        "SET failed_count=EXCLUDED.failed_count, "
                        "locked_until=EXCLUDED.locked_until, "
                        "updated_at=EXCLUDED.updated_at",
                        (attempt_key, failed, locked_until, now))
                conn.commit()
            return locked_until
        with self._conn() as c:
            row = c.execute(
                "SELECT failed_count, locked_until FROM "
                "auth_login_attempts WHERE attempt_key=?",
                (attempt_key,)).fetchone()
            failed = (row["failed_count"] if row else 0) + 1
            locked_until = row["locked_until"] if row else None
            if failed >= max_failed:
                locked_until = (
                    now_dt + timedelta(seconds=lock_seconds)).isoformat()
                failed = 0
            c.execute(
                "INSERT OR REPLACE INTO auth_login_attempts "
                "VALUES (?,?,?,?)",
                (attempt_key, failed, locked_until, now))
        return locked_until

    def reset_login_failures(self, attempt_key: str) -> None:
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "DELETE FROM auth_login_attempts "
                        "WHERE attempt_key=%s", (attempt_key,))
                conn.commit()
            return
        with self._conn() as c:
            c.execute(
                "DELETE FROM auth_login_attempts WHERE attempt_key=?",
                (attempt_key,))


def _template_sections(project_id: str, analysis: dict | None, docs: list[dict], missing: list[str]) -> dict:
    """Khung báo cáo deterministic từ evidence; mỗi claim gắn nguồn."""
    if analysis:
        overdue = ", ".join(i["issue_key"] for i in analysis["overdue"]) or "không có"
        blockers = "; ".join(
            f'{i["issue_key"]} ({i.get("blocker") or i["status"]})' for i in analysis["blockers"]
        ) or "không có"
        progress = (
            f'Sprint có {analysis["total_issues"]} issue tính đến {analysis["as_of"]}; '
            f'{len(analysis["overdue"])} issue quá hạn: {overdue} [nguồn: Jira].'
        )
        blocker_text = f'Issue bị chặn: {blockers} [nguồn: Jira].'
        actions = (
            "Gỡ chặn các issue trên và cập nhật hạn cho issue quá hạn [nguồn: Jira]."
            if analysis["blockers"] or analysis["overdue"]
            else "Tiếp tục theo kế hoạch sprint [nguồn: Jira]."
        )
    else:
        progress = "Chưa lấy được dữ kiện Jira nên chưa kết luận tiến độ."
        blocker_text = "Chưa lấy được dữ kiện Jira nên chưa rõ việc bị chặn."
        actions = "Kiểm tra lại mock Jira rồi tạo lại báo cáo."
    if docs:
        def _risk_line(d):
            if d.get("uat") or d.get("risk"):
                return f'{d["document_id"]}: UAT {d.get("uat")}, rủi ro {d.get("risk")} [nguồn: {d["document_id"]}]'
            excerpt = " ".join(str(d.get("excerpt", "")).split())
            # Bỏ phần siêu dữ liệu lặp trong trích đoạn RAG, chỉ giữ ý chính.
            excerpt = excerpt.split("Document ID:")[0].strip()
            if len(excerpt) > 180:
                excerpt = excerpt[:177].rstrip() + "..."
            return f'{d["document_id"]}: {excerpt} [nguồn: {d["document_id"]}]'
        risks = "\n".join(_risk_line(d) for d in docs)
    else:
        risks = "Thiếu bằng chứng tài liệu nên chưa đánh giá được rủi ro/mốc thời gian."
    return {
        "progress": progress,
        "blockers": blocker_text,
        "risks": risks,
        "actions": actions,
        "missing": "; ".join(missing) if missing else "Không có mục thiếu bằng chứng.",
    }


def _gather_evidence(*, project_id: str, allowed_project: str, today: date,
                     sprint_id: int, jira=None, manifest_path=None,
                     step=None) -> dict:
    """Gom lại bằng chứng Jira + RAG/tài liệu tại thời điểm gọi.

    Dùng chung khi tạo báo cáo, kiểm tra lệch và tạo lại nội dung.
    Báo cáo đã lưu là bản chụp; hàm này không tự sửa bản chụp.
    """
    def record(name, status, detail=""):
        if step is not None:
            step(name, status, detail)

    if project_id != allowed_project:
        record("permission_check", "blocked",
               f"allowed={allowed_project} target={project_id}")
        raise PermissionError(
            f"Không có quyền xem project {project_id} "
            f"(quyền hiện tại: {allowed_project}).")
    record("permission_check", "ok", f"project={project_id}")
    missing: list[str] = []
    analysis = None
    try:
        issues = jira.get_sprint_issues(project_id, sprint_id, allowed_project)
        if not issues:
            record("gather_jira", "error",
                   f"jira_empty_sprint: project={project_id} "
                   f"sprint_id={sprint_id} issues=0")
            missing.append(
                "Thiếu bằng chứng Jira: không có issue nào được trả về cho "
                f"sprint {sprint_id} của {project_id} "
                "(sprint có thể không tồn tại).")
        else:
            analysis = summarize_sprint(issues, today)
            for item in analysis["blockers"]:
                if item.get("blocker"):
                    item["blocker"], _flags = sanitize_untrusted_text(
                        str(item["blocker"]))
            record("gather_jira", "ok",
                   f'{analysis["total_issues"]} issues, '
                   f'overdue={len(analysis["overdue"])}, '
                   f'blockers={len(analysis["blockers"])}, '
                   f'as_of={analysis["as_of"]}')
    except JiraNotFound as exc:
        record("gather_jira", "error", f"jira_not_found: {exc}")
        missing.append(
            f"Thiếu bằng chứng Jira: không tìm thấy sprint {sprint_id} của "
            f"{project_id} (jira_not_found).")
    except JiraAccessDenied:
        record("gather_jira", "blocked", "mock Jira 403")
        raise PermissionError(f"Mock Jira từ chối project {project_id} (403).")
    except JiraUnavailable as exc:
        record("gather_jira", "error", f"jira_unavailable: {exc}")
        missing.append(
            "Thiếu bằng chứng Jira: mock Jira không phản hồi "
            "(jira_unavailable).")

    docs, docs_warning = gather_docs_with_status(project_id, manifest_path)
    if docs_warning:
        missing.append(
            "Thiếu bằng chứng RAG: " + docs_warning +
            "; bằng chứng tài liệu dưới đây lấy từ manifest dự phòng.")
    if docs:
        flagged = [d["document_id"] for d in docs if d.get("injection_flags")]
        record("gather_docs", "ok" if not docs_warning else "error",
               "source=" + str(docs[0].get("source", "manifest")) +
               " citations=" + ",".join(d["document_id"] for d in docs) +
               (f" injection_flagged={','.join(flagged)}" if flagged else "") +
               (f" {docs_warning}" if docs_warning else ""))
    else:
        record("gather_docs", "error", "không tìm thấy tài liệu của project")
        missing.append(
            "Thiếu bằng chứng tài liệu: không tìm thấy tài liệu được phép "
            "của project.")
    return {
        "project_id": project_id, "sprint_id": sprint_id,
        "as_of": today.isoformat(), "captured_at": _now(),
        "analysis": analysis, "docs": docs, "missing": missing,
    }


def _draft_from_evidence(evidence: dict, llm_fn=None, usage_fn=None,
                         step=None) -> tuple[dict, str]:
    """Soạn năm mục từ bằng chứng; model lỗi thì khung mẫu Python."""
    # Bản sao: ghi chú model lỗi thuộc bản nháp, không thuộc bằng chứng
    # Jira/RAG; nếu ghi vào evidence, kiểm tra lệch sẽ báo sai.
    missing = list(evidence["missing"])
    sections = _template_sections(
        evidence["project_id"], evidence["analysis"], evidence["docs"], missing)
    draft_text = None
    if llm_fn is not None:
        try:
            draft_text = llm_fn(evidence)
            usage = usage_fn() if usage_fn else {}
            usage_detail = ""
            if usage:
                usage_detail = (
                    f' model={usage.get("model")} '
                    f'prompt_tokens={usage.get("prompt_tokens")} '
                    f'completion_tokens={usage.get("completion_tokens")} '
                    f'estimated_cost_usd={usage.get("estimated_cost_usd")} '
                    f'latency_ms={usage.get("latency_ms")}')
            if step:
                step("draft_report", "ok",
                     "LLM soạn nháp từ evidence" + usage_detail)
        except Exception as exc:  # partial failure: không sập workflow
            if step:
                step("draft_report", "error",
                     f"LLM lỗi, dùng template Python: {exc}")
            missing.append(
                "LLM không soạn được nháp; bản nháp do template Python "
                "tạo từ evidence.")
            sections = _template_sections(
                evidence["project_id"], evidence["analysis"],
                evidence["docs"], missing)
    elif step:
        step("draft_report", "ok", "template Python soạn nháp từ evidence")
    if not draft_text:
        draft_text = "\n".join(f"{k}: {v}" for k, v in sections.items())
    return sections, draft_text


def create_report(store: ReportStore, *, project_id: str, allowed_project: str,
                  today: date, sprint_id: int = 12, jira=None, llm_fn=None,
                  manifest_path=None, actor: str = "system", usage_fn=None) -> dict:
    """Chạy workflow ≥3 bước: Jira evidence -> docs evidence -> draft."""
    trace: list[dict] = []

    def step(name: str, status: str, detail: str = ""):
        trace.append({"step": name, "status": status,
                      "detail": redact(detail), "at": _now()})

    evidence = _gather_evidence(
        project_id=project_id, allowed_project=allowed_project, today=today,
        sprint_id=sprint_id, jira=jira, manifest_path=manifest_path, step=step)
    sections, draft_text = _draft_from_evidence(
        evidence, llm_fn=llm_fn, usage_fn=usage_fn, step=step)
    report = {
        "id": "rpt-" + uuid.uuid4().hex[:8],
        "project_id": project_id,
        "status": "draft",
        "reviewer": None,
        "reject_reason": None,
        "draft": {"sections": sections, "text": draft_text, "revision": 0,
                  "created_by": actor, "freshness_changed": False},
        "evidence": evidence,
        "trace": trace,
        "created_at": _now(),
    }
    step("draft", "ok", f'report_id={report["id"]}, chờ PM submit')
    store.save(report)
    store.audit(report["id"], "created", actor, f"project={project_id}")
    return report


def _evidence_summary(evidence: dict) -> dict:
    analysis = evidence.get("analysis") or {}
    return {
        "total_issues": analysis.get("total_issues"),
        "overdue": [i.get("issue_key") for i in analysis.get("overdue", [])],
        "blockers": [i.get("issue_key") for i in analysis.get("blockers", [])],
        "citations": [d.get("document_id") for d in evidence.get("docs", [])],
        "missing": list(evidence.get("missing", [])),
        "as_of": evidence.get("as_of") or analysis.get("as_of"),
        "sprint_id": evidence.get("sprint_id", 12),
        "captured_at": evidence.get("captured_at"),
    }


def check_report_freshness(store: ReportStore, report_id: str, actor: str,
                           *, jira=None, manifest_path=None) -> dict:
    """So bản chụp trong báo cáo với Jira + RAG hiện tại, không sửa báo cáo."""
    report = _get_or_raise(store, report_id)
    snapshot = _evidence_summary(report["evidence"])
    as_of_raw = snapshot.get("as_of")
    try:
        as_of = date.fromisoformat(str(as_of_raw)) if as_of_raw else date.today()
    except ValueError:
        as_of = date.today()
    current_evidence = _gather_evidence(
        project_id=report["project_id"],
        allowed_project=report["project_id"], today=as_of,
        sprint_id=int(snapshot.get("sprint_id") or 12), jira=jira,
        manifest_path=manifest_path)
    current = _evidence_summary(current_evidence)
    differences = []
    labels = {
        "total_issues": "Tổng số issue",
        "overdue": "Issue quá hạn",
        "blockers": "Issue bị chặn",
        "citations": "Citation tài liệu",
        "missing": "Phần thiếu bằng chứng",
    }
    for field, label in labels.items():
        if snapshot.get(field) != current.get(field):
            differences.append({
                "field": field, "label": label,
                "snapshot": snapshot.get(field), "current": current.get(field),
            })
    changed = bool(differences)
    can_refresh = changed and report["status"] in ("draft", "rejected")
    if not changed:
        hint = "Dữ kiện hiện tại còn khớp bản chụp; không cần tạo lại."
    elif can_refresh:
        hint = ("Dữ kiện đã lệch; PM bấm Tạo lại nội dung để cập nhật "
                "bản chụp, revision tăng và audit ghi refreshed.")
    elif report["status"] == "awaiting_review":
        hint = ("Dữ kiện đã lệch nhưng báo cáo đang chờ duyệt; không sửa "
                "lặng lẽ. PM từ chối rồi revise/tạo lại, hoặc tạo báo cáo mới.")
    else:
        hint = ("Dữ kiện đã lệch nhưng báo cáo đã duyệt/đã gửi; giữ nguyên "
                "bản đã duyệt/gửi làm bằng chứng, tạo báo cáo mới nếu cần số mới.")
    result = {
        "report_id": report_id, "status": report["status"],
        "checked_at": _now(), "changed": changed,
        "can_refresh": can_refresh, "snapshot": snapshot,
        "current": current, "differences": differences, "action_hint": hint,
    }
    report["draft"] = {**report["draft"],
                       "freshness_changed": changed,
                       "freshness_checked_at": result["checked_at"]}
    store.save_if_status(report, report["status"])
    store.audit(report_id, "freshness_checked", actor,
                "changed=true" if changed else "changed=false")
    return redact(result)


def refresh_report(store: ReportStore, report_id: str, actor: str, *,
                   jira=None, llm_fn=None, manifest_path=None,
                   usage_fn=None) -> dict:
    """Tạo lại nội dung từ dữ kiện mới, chỉ draft/rejected.

    Báo cáo là bản chụp: đã duyệt/đã gửi/đang chờ duyệt không bị sửa
    lặng lẽ. Refresh giữ nguyên trạng thái, tăng revision, ghi audit.
    """
    report = _get_or_raise(store, report_id)
    if report["status"] not in ("draft", "rejected"):
        store.audit(report_id, "refresh_blocked", actor,
                    f'status={report["status"]}')
        raise ConflictError(
            "Chỉ tạo lại nội dung khi draft hoặc rejected; hiện tại: "
            f'{report["status"]}. Báo cáo đã duyệt/đã gửi giữ nguyên, '
            "hãy tạo báo cáo mới nếu cần số mới.")
    snapshot = _evidence_summary(report["evidence"])
    as_of_raw = snapshot.get("as_of")
    try:
        as_of = date.fromisoformat(str(as_of_raw)) if as_of_raw else date.today()
    except ValueError:
        as_of = date.today()
    trace_steps: list[dict] = []

    def step(name, status, detail=""):
        trace_steps.append({"step": name, "status": status,
                            "detail": redact(detail), "at": _now()})

    evidence = _gather_evidence(
        project_id=report["project_id"],
        allowed_project=report["project_id"], today=as_of,
        sprint_id=int(snapshot.get("sprint_id") or 12), jira=jira,
        manifest_path=manifest_path, step=step)
    sections, draft_text = _draft_from_evidence(
        evidence, llm_fn=llm_fn, usage_fn=usage_fn, step=step)
    old_status = report["status"]
    revision = int(report["draft"].get("revision", 0)) + 1
    report["evidence"] = evidence
    report["draft"] = {**report["draft"], "sections": sections,
                       "text": draft_text, "revision": revision,
                       "freshness_changed": False}
    report["trace"].extend(trace_steps)
    report["trace"].append({
        "step": "refresh", "status": "ok",
        "detail": f"actor={actor}, revision={revision}", "at": _now()})
    if not store.save_if_status(report, old_status):
        store.audit(report_id, "refresh_blocked", actor,
                    "đua trạng thái: đã có lượt khác xử lý")
        raise ConflictError(
            "Báo cáo vừa được xử lý bởi lượt khác; tải lại trước khi tạo lại.")
    store.audit(report_id, "refreshed", actor, f"revision={revision}")
    return report

def _get_or_raise(store: ReportStore, report_id: str) -> dict:
    report = store.get(report_id)
    if report is None:
        raise NotFoundError(f"Không tìm thấy báo cáo {report_id}")
    return report


def _transition(store: ReportStore, report_id: str, actor: str, *,
                from_status: str, to_status: str, action: str,
                audit_action: str, detail: str = "", mutate=None) -> dict:
    report = _get_or_raise(store, report_id)
    if report["status"] != from_status:
        store.audit(report_id, f"{action}_blocked", actor,
                    f'status={report["status"]}')
        raise ConflictError(
            f'Chỉ {action} được khi {from_status}; hiện tại: {report["status"]}')
    if mutate:
        mutate(report)
    report["status"] = to_status
    report["trace"].append({"step": action, "status": "ok",
                             "detail": detail or f"actor={actor}", "at": _now()})
    if not store.save_if_status(report, from_status):
        store.audit(report_id, f"{action}_blocked", actor,
                    "đua trạng thái: đã có lượt khác xử lý")
        raise ConflictError(
            "Báo cáo vừa được xử lý bởi lượt khác; tải lại để xem trạng thái mới.")
    store.audit(report_id, audit_action, actor, detail)
    return report


def submit_report(store: ReportStore, report_id: str, actor: str) -> dict:
    """draft -> awaiting_review: PM chính thức trình báo cáo để duyệt."""
    def _clear(report):
        report["reviewer"] = None
        report["reject_reason"] = None
        report["draft"]["submitted_at"] = _now()
    return _transition(store, report_id, actor, from_status="draft",
                       to_status="awaiting_review", action="submit",
                       audit_action="submitted", mutate=_clear)


def revise_report(store: ReportStore, report_id: str, actor: str,
                  note: str | None = None) -> dict:
    """rejected -> draft: mở bản sửa, tăng số lần sửa, giữ lý do từ chối
    trong audit; submit lại mới xóa lý do hiển thị."""
    def _bump(report):
        report["draft"]["revision"] = int(report["draft"].get("revision", 0)) + 1
        if note:
            report["draft"]["revision_note"] = note
    return _transition(store, report_id, actor, from_status="rejected",
                       to_status="draft", action="revise",
                       audit_action="revised", detail=note or "",
                       mutate=_bump)


def _block_self_review(store: ReportStore, report: dict, reviewer: str,
                       action: str) -> None:
    """Patch 03: người tạo không tự duyệt/từ chối báo cáo của mình.

    Tách người tạo và người duyệt là kiểm soát bốn mắt: PM tạo phải
    nhờ PM/quản trị khác duyệt. Chặn bằng code + ghi audit, không
    dựa vào giao diện ẩn nút.
    """
    creator = (report.get("draft") or {}).get("created_by")
    if creator and creator == reviewer:
        store.audit(report["id"], f"{action}_blocked_self", reviewer,
                    f"creator={creator}")
        raise PermissionError(
            "Người tạo không tự duyệt/từ chối báo cáo của mình; "
            "cần PM khác duyệt.")


def approve_report(store: ReportStore, report_id: str, reviewer: str) -> dict:
    report = _get_or_raise(store, report_id)
    if report["status"] != "awaiting_review":
        store.audit(report_id, "approve_blocked", reviewer, f'status={report["status"]}')
        raise ConflictError(f'Chỉ duyệt được khi awaiting_review; hiện tại: {report["status"]}')
    _block_self_review(store, report, reviewer, "approve")
    report["status"] = "approved"
    report["reviewer"] = reviewer
    report["trace"].append({"step": "approve", "status": "ok", "detail": f"reviewer={reviewer}", "at": _now()})
    if not store.save_if_status(report, "awaiting_review"):
        store.audit(report_id, "approve_blocked", reviewer, "đua trạng thái: đã có lượt khác xử lý")
        raise ConflictError("Báo cáo vừa được xử lý bởi lượt khác; tải lại để xem trạng thái mới.")
    store.audit(report_id, "approved", reviewer)
    return report


def reject_report(store: ReportStore, report_id: str, reviewer: str, reason: str | None = None) -> dict:
    report = _get_or_raise(store, report_id)
    if report["status"] != "awaiting_review":
        store.audit(report_id, "reject_blocked", reviewer, f'status={report["status"]}')
        raise ConflictError(f'Chỉ từ chối được khi awaiting_review; hiện tại: {report["status"]}')
    _block_self_review(store, report, reviewer, "reject")
    if not (reason or "").strip():
        raise ConflictError("Từ chối phải ghi lý do để PM sửa lại.")
    reason = reason.strip()
    report["status"] = "rejected"
    report["reviewer"] = reviewer
    report["reject_reason"] = reason
    report["trace"].append({"step": "reject", "status": "ok", "detail": f"reviewer={reviewer}", "at": _now()})
    if not store.save_if_status(report, "awaiting_review"):
        store.audit(report_id, "reject_blocked", reviewer, "đua trạng thái: đã có lượt khác xử lý")
        raise ConflictError("Báo cáo vừa được xử lý bởi lượt khác; tải lại để xem trạng thái mới.")
    store.audit(report_id, "rejected", reviewer, reason or "")
    return report


def send_report(store: ReportStore, report_id: str, actor: str = "pm") -> dict:
    """Gửi mô phỏng: chỉ khi approved; ghi audit log; gửi lần hai bị chặn."""
    report = _get_or_raise(store, report_id)
    if report["status"] != "approved":
        store.audit(report_id, "send_blocked", actor, f'status={report["status"]}')
        report["trace"].append({"step": "send", "status": "blocked",
                                 "detail": f'chưa duyệt, status={report["status"]}', "at": _now()})
        store.save(report)
        raise ConflictError(
            f'Chưa được gửi: báo cáo đang ở trạng thái {report["status"]}, cần approved.'
        )
    problems = verify_report_facts(report)
    if problems:
        store.audit(report_id, "send_blocked_fact_check", actor, "; ".join(problems))
        report["trace"].append({"step": "fact_check", "status": "blocked",
                                 "detail": redact("; ".join(problems)), "at": _now()})
        store.save(report)
        raise ConflictError(
            "Chưa được gửi: kiểm fact/citation không đạt — " + "; ".join(problems))
    report["trace"].append({"step": "fact_check", "status": "ok",
                             "detail": "mọi citation nằm trong bằng chứng đã gom",
                             "at": _now()})
    report["status"] = "sent"
    report["trace"].append({"step": "send", "status": "ok",
                             "detail": "gửi mô phỏng, đã ghi audit log", "at": _now()})
    if not store.save_if_status(report, "approved"):
        store.audit(report_id, "send_blocked", actor, "đua trạng thái: đã có lượt gửi khác")
        raise ConflictError("Báo cáo vừa được gửi bởi lượt khác; không gửi lần hai.")
    store.audit(report_id, "sent", actor, f'reviewer={report.get("reviewer")}')
    return report


def assign_report(store: ReportStore, report_id: str, actor: str,
                  assignee: str) -> dict:
    """Gán người duyệt; chỉ đổi người phụ trách, không đổi trạng thái."""
    report = _get_or_raise(store, report_id)
    if report["status"] in ("approved", "sent"):
        raise ConflictError(
            f'Báo cáo đã {report["status"]}, không gán người duyệt nữa.')
    if assignee == (report.get("draft") or {}).get("created_by"):
        raise ConflictError(
            "Không gán người tạo làm người duyệt báo cáo của chính họ; "
            "chọn PM khác.")
    old_status = report["status"]
    report["draft"]["assignee"] = assignee
    report["trace"].append({
        "step": "assign", "status": "ok",
        "detail": f"actor={actor}, assignee={assignee}", "at": _now()})
    if not store.save_if_status(report, old_status):
        raise ConflictError("Báo cáo vừa được xử lý bởi lượt khác; tải lại.")
    store.audit(report_id, "assigned", actor, f"assignee={assignee}")
    return report


def bulk_approve_reports(store: ReportStore, report_ids: list[str],
                         actor: str) -> list[dict]:
    """Duyệt hàng loạt từng bản độc lập, báo kết quả từng bản.

    Mỗi bản vẫn qua cổng trạng thái awaiting_review và kiểm
    fact/citation trước duyệt; một bản hỏng không kéo các bản khác.
    """
    results = []
    for report_id in report_ids:
        try:
            report = _get_or_raise(store, report_id)
            problems = verify_report_facts(report)
            if problems:
                store.audit(report_id, "bulk_approve_blocked_fact_check",
                            actor, "; ".join(problems))
                results.append({
                    "id": report_id, "ok": False,
                    "status": report["status"],
                    "error": "Kiểm fact/citation không đạt: "
                             + "; ".join(problems)})
                continue
            approved = approve_report(store, report_id, actor)
            results.append({"id": report_id, "ok": True,
                            "status": approved["status"], "error": None})
        except (NotFoundError, ConflictError, PermissionError) as exc:
            current = store.get(report_id)
            results.append({
                "id": report_id, "ok": False,
                "status": current["status"] if current else None,
                "error": redact(str(exc))})
    return results


def compare_with_previous(store: ReportStore, report_id: str) -> dict:
    """So bản này với báo cáo kỳ trước cùng project/sprint."""
    report = _get_or_raise(store, report_id)
    previous = store.previous_report(report)
    current = _evidence_summary(report["evidence"])
    if previous is None:
        return {"report_id": report_id, "previous": None,
                "current": current, "differences": [],
                "message": "Chưa có báo cáo kỳ trước cùng project/sprint."}
    before = _evidence_summary(previous["evidence"])
    differences = []
    labels = {"total_issues": "Tổng số issue", "overdue": "Issue quá hạn",
              "blockers": "Issue bị chặn", "citations": "Citation tài liệu"}
    for field, label in labels.items():
        if before.get(field) != current.get(field):
            differences.append({
                "field": field, "label": label,
                "previous": before.get(field), "current": current.get(field)})
    return {
        "report_id": report_id,
        "previous": {"id": previous["id"], "status": previous["status"],
                     "created_at": previous["created_at"], **before},
        "current": current, "differences": differences,
        "message": ("Có thay đổi so với kỳ trước." if differences
                    else "Không đổi so với kỳ trước."),
    }


def next_schedule_run(weekday: int, time_text: str,
                      now: datetime | None = None) -> str:
    """Lần chạy kế tiếp theo thứ/giờ địa phương của máy chủ.

    weekday: 0=thứ Hai ... 6=Chủ Nhật. Giờ đã qua hôm nay thì tuần sau.
    """
    current = (now or datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))).astimezone(ZoneInfo("Asia/Ho_Chi_Minh"))
    hour, minute = (int(part) for part in time_text.split(":"))
    days_ahead = (weekday - current.weekday()) % 7
    candidate = current.replace(hour=hour, minute=minute, second=0,
                                microsecond=0) + timedelta(days=days_ahead)
    if candidate <= current:
        candidate += timedelta(days=7)
    return candidate.isoformat()
