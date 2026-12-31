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
import sqlite3
import time
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from app.services.analysis import summarize_sprint
from app.services.docs_evidence import gather_docs_with_status
from app.services.jira_client import JiraAccessDenied, JiraNotFound, JiraUnavailable
from app.services.security import redact, sanitize_untrusted_text, verify_report_facts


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
                      assignee=None, sla_overdue_before=None,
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
            where.append(f"(id {like} {ph} OR draft{cast} {like} {ph} "
                         f"OR evidence{cast} {like} {ph})")
            params.extend([f"%{q}%"] * 3)
        if assignee:
            add(f"draft->>'assignee' = {ph}" if pg else
                f"json_extract(draft, '$.assignee') = {ph}", assignee)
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
            add(f"status = 'awaiting_review' AND updated_at < {ph}",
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
                            "ELSE 1 END, updated_at ASC, id ASC"),
        "newest": "created_at DESC, id DESC",
        "oldest": "created_at ASC, id ASC",
        "updated_newest": "updated_at DESC, id DESC",
    }

    def query_reports(self, project_ids: list[str], *, status=None,
                      q=None, assignee=None, sla_overdue_before=None,
                      project_id=None, sprint_id=None, creator=None,
                      created_from=None, created_to=None,
                      updated_from=None, updated_to=None,
                      has_blocker=False, has_overdue=False,
                      missing_evidence=False, freshness_changed=False,
                      sort: str = "priority",
                      page: int = 1,
                      page_size: int = 20) -> tuple[list[dict], int]:
        """Danh sách lọc/tìm/sắp xếp/phân trang phía server.

        Chỉ trả một trang (mặc định 20) kèm tổng số khớp bộ lọc;
        không tải toàn bộ kho về giao diện.
        """
        if not project_ids:
            return [], 0
        offset = (page - 1) * page_size
        order = self._SORTS.get(sort, self._SORTS["priority"])
        clause, params = self._report_where(
            project_ids, status=status, q=q, assignee=assignee,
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
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO report_comments(report_id, author, role, "
                        "body, at) VALUES (%s,%s,%s,%s,%s) RETURNING id",
                        (report_id, author, role, comment["body"], comment["at"]))
                    comment["id"] = cur.fetchone()[0]
                conn.commit()
            return comment
        with self._conn() as c:
            cur = c.execute(
                "INSERT INTO report_comments(report_id, author, role, body, at) "
                "VALUES (?,?,?,?,?)",
                (report_id, author, role, comment["body"], comment["at"]))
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
            return [dict(zip(cols, r)) for r in rows]
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, report_id, author, role, body, at "
                "FROM report_comments WHERE report_id=? ORDER BY id",
                (report_id,)).fetchall()
        return [dict(r) for r in rows]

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
                        "AND id<>%s AND created_at<%s AND "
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
                "AND created_at<? AND "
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
                        "sprint_id, next_run_at, updated_by, updated_at "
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
                        "INSERT INTO report_schedules VALUES "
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
                c.execute("INSERT OR REPLACE INTO report_schedules "
                          "VALUES (?,?,?,?,?,?,?,?)", values)
        return self.get_schedule(schedule["project_id"])

    def claim_due_schedule(self, project_id: str, now_iso: str,
                           next_run_at: str) -> dict | None:
        """Giành một lượt chạy lịch đến hạn; hai tiến trình chỉ một thắng."""
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE report_schedules SET next_run_at=%s "
                        "WHERE project_id=%s AND enabled=1 AND next_run_at<=%s",
                        (next_run_at, project_id, now_iso))
                    changed = cur.rowcount
                conn.commit()
            return self.get_schedule(project_id) if changed == 1 else None
        with self._conn() as c:
            cur = c.execute(
                "UPDATE report_schedules SET next_run_at=? "
                "WHERE project_id=? AND enabled=1 AND next_run_at<=?",
                (next_run_at, project_id, now_iso))
            changed = cur.rowcount
        return self.get_schedule(project_id) if changed == 1 else None

    def audit(self, report_id: str, action: str, actor: str, detail: str = "") -> None:
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO audit_log(report_id, action, actor, "
                        "detail, at) VALUES (%s,%s,%s,%s,%s)",
                        (report_id, action, actor, redact(detail), _now()),
                    )
                conn.commit()
            return
        with self._conn() as c:
            c.execute(
                "INSERT INTO audit_log(report_id, action, actor, detail, at) VALUES (?,?,?,?,?)",
                (report_id, action, actor, redact(detail), _now()),
            )

    def audit_entries(self, report_id: str) -> list[dict]:
        if self.backend == "postgresql":
            with self._pg_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT action, actor, detail, at FROM audit_log "
                        "WHERE report_id=%s ORDER BY id",
                        (report_id,),
                    )
                    rows = cur.fetchall()
                    cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in rows]
        with self._conn() as c:
            rows = c.execute(
                "SELECT action, actor, detail, at FROM audit_log WHERE report_id=? ORDER BY id",
                (report_id,),
            ).fetchall()
        return [dict(r) for r in rows]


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
            return f'{d["document_id"]}: {d.get("excerpt", "")[:180]} [nguồn: {d["document_id"]}]'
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


def approve_report(store: ReportStore, report_id: str, reviewer: str) -> dict:
    report = _get_or_raise(store, report_id)
    if report["status"] != "awaiting_review":
        store.audit(report_id, "approve_blocked", reviewer, f'status={report["status"]}')
        raise ConflictError(f'Chỉ duyệt được khi awaiting_review; hiện tại: {report["status"]}')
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
        except (NotFoundError, ConflictError) as exc:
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
    current = now or datetime.now().astimezone()
    hour, minute = (int(part) for part in time_text.split(":"))
    days_ahead = (weekday - current.weekday()) % 7
    candidate = current.replace(hour=hour, minute=minute, second=0,
                                microsecond=0) + timedelta(days=days_ahead)
    if candidate <= current:
        candidate += timedelta(days=7)
    return candidate.isoformat()
