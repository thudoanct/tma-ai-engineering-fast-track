"""Workflow Tuần 6 giữ nguyên, gia cố Tuần 7 (F03+F04 + security).

Tuần 7 thêm: trace/audit che secret, cờ injection trong bằng chứng,
kiểm fact/citation bằng code trước khi gửi (claim không nguồn hoặc
citation bịa -> chặn gửi 409), actor thật từ bearer token ghi audit.
Quyền project/vai trò kiểm ở app/main.py trước khi vào workflow;
kiểm allowed_project ở đây là lớp chặn thứ hai.

Workflow gốc: gom bằng chứng -> soạn nháp -> chờ duyệt.

Máy trạng thái ép bằng code:
    draft -> awaiting_review -> approved -> sent
                             -> rejected
Chỉ approved mới gửi được; gửi mô phỏng ghi audit log. Chuyển trạng
thái sai -> ConflictError (API trả 409). Trái quyền -> PermissionError
(API trả 403), không lộ dữ kiện project khác.

Nguyên tắc giữ nguyên từ Tuần 5: code kiểm quyền + trạng thái, Python
tính số (analysis), model chỉ viết văn; một nguồn lỗi thì ghi missing
evidence, không bịa (partial failure an toàn).
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import date, datetime, timezone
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
    """SQLite lưu reports + audit log, tạo file khi chạy."""

    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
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

    def _conn(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def save(self, report: dict) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT OR REPLACE INTO reports VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    report["id"], report["project_id"], report["status"],
                    report.get("reviewer"), report.get("reject_reason"),
                    json.dumps(redact(report["draft"]), ensure_ascii=False),
                    json.dumps(redact(report["evidence"]), ensure_ascii=False),
                    json.dumps(redact(report["trace"]), ensure_ascii=False),
                    report["created_at"], _now(),
                ),
            )

    def get(self, report_id: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM reports WHERE id=?", (report_id,)).fetchone()
        if row is None:
            return None
        return {
            "id": row["id"], "project_id": row["project_id"], "status": row["status"],
            "reviewer": row["reviewer"], "reject_reason": row["reject_reason"],
            "draft": json.loads(row["draft"]), "evidence": json.loads(row["evidence"]),
            "trace": json.loads(row["trace"]), "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def audit(self, report_id: str, action: str, actor: str, detail: str = "") -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO audit_log(report_id, action, actor, detail, at) VALUES (?,?,?,?,?)",
                (report_id, action, actor, redact(detail), _now()),
            )

    def audit_entries(self, report_id: str) -> list[dict]:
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


def create_report(store: ReportStore, *, project_id: str, allowed_project: str,
                  today: date, sprint_id: int = 12, jira=None, llm_fn=None,
                  manifest_path=None, actor: str = "system", usage_fn=None) -> dict:
    """Chạy workflow ≥3 bước: Jira evidence -> docs evidence -> draft -> awaiting_review."""
    trace: list[dict] = []

    def step(name: str, status: str, detail: str = ""):
        trace.append({"step": name, "status": status,
                      "detail": redact(detail), "at": _now()})

    # Kiểm quyền bằng code trước mọi lời gọi lấy dữ kiện.
    if project_id != allowed_project:
        step("permission_check", "blocked", f"allowed={allowed_project} target={project_id}")
        raise PermissionError(
            f"Không có quyền xem project {project_id} (quyền hiện tại: {allowed_project})."
        )
    step("permission_check", "ok", f"project={project_id}")

    missing: list[str] = []

    # Bước 1: bằng chứng Jira qua tool chỉ-đọc + Python tính số.
    analysis = None
    try:
        issues = jira.get_sprint_issues(project_id, sprint_id, allowed_project)
        if not issues:
            # Sprint không tồn tại/không có issue: mock Jira trả danh sách
            # rỗng thay vì 404. Không kết luận "sprint có 0 issue" như một
            # dữ kiện chắc chắn; ghi rõ thiếu bằng chứng Jira.
            step("gather_jira", "error",
                 f"jira_empty_sprint: project={project_id} sprint_id={sprint_id} issues=0")
            missing.append(
                f"Thiếu bằng chứng Jira: không có issue nào được trả về cho "
                f"sprint {sprint_id} của {project_id} (sprint có thể không tồn tại)."
            )
        else:
            analysis = summarize_sprint(issues, today)
            for item in analysis["blockers"]:
                if item.get("blocker"):
                    item["blocker"], _flags = sanitize_untrusted_text(str(item["blocker"]))
            step("gather_jira", "ok",
                 f'{analysis["total_issues"]} issues, overdue={len(analysis["overdue"])}, '
                 f'blockers={len(analysis["blockers"])}, as_of={analysis["as_of"]}')
    except JiraNotFound as exc:
        step("gather_jira", "error", f"jira_not_found: {exc}")
        missing.append(
            f"Thiếu bằng chứng Jira: không tìm thấy sprint {sprint_id} của "
            f"{project_id} (jira_not_found)."
        )
    except JiraAccessDenied:
        step("gather_jira", "blocked", "mock Jira 403")
        raise PermissionError(f"Mock Jira từ chối project {project_id} (403).")
    except JiraUnavailable as exc:
        step("gather_jira", "error", f"jira_unavailable: {exc}")
        missing.append("Thiếu bằng chứng Jira: mock Jira không phản hồi (jira_unavailable).")

    # Bước 2: bằng chứng tài liệu đúng project, kèm citation document_id.
    docs, docs_warning = gather_docs_with_status(project_id, manifest_path)
    if docs_warning:
        # RAG outage: nói rõ phần thiếu, không lặng lẽ dùng dự phòng.
        missing.append(
            "Thiếu bằng chứng RAG: " + docs_warning +
            "; bằng chứng tài liệu dưới đây lấy từ manifest dự phòng."
        )
    if docs:
        flagged = [d["document_id"] for d in docs if d.get("injection_flags")]
        step("gather_docs", "ok" if not docs_warning else "error",
             "source=" + str(docs[0].get("source", "manifest")) +
             " citations=" + ",".join(d["document_id"] for d in docs) +
             (f" injection_flagged={','.join(flagged)}" if flagged else "") +
             (f" {docs_warning}" if docs_warning else ""))
    else:
        step("gather_docs", "error", "không tìm thấy tài liệu của project")
        missing.append("Thiếu bằng chứng tài liệu: không tìm thấy tài liệu được phép của project.")

    evidence = {"project_id": project_id, "analysis": analysis, "docs": docs, "missing": missing}
    sections = _template_sections(project_id, analysis, docs, missing)

    # Bước 3: soạn nháp. LLM viết văn; lỗi/thiếu key -> template Python.
    draft_text = None
    if llm_fn is not None:
        try:
            draft_text = llm_fn(evidence)
            usage = usage_fn() if usage_fn else {}
            usage_detail = ""
            if usage:
                usage_detail = (
                    f' model={usage.get("model")} prompt_tokens={usage.get("prompt_tokens")}'
                    f' completion_tokens={usage.get("completion_tokens")}'
                    f' estimated_cost_usd={usage.get("estimated_cost_usd")}'
                    f' latency_ms={usage.get("latency_ms")}')
            step("draft_report", "ok", "LLM soạn nháp từ evidence" + usage_detail)
        except Exception as exc:  # partial failure: không sập workflow
            step("draft_report", "error", f"LLM lỗi, dùng template Python: {exc}")
            missing.append("LLM không soạn được nháp; bản nháp do template Python tạo từ evidence.")
            sections = _template_sections(project_id, analysis, docs, missing)
    else:
        step("draft_report", "ok", "template Python soạn nháp từ evidence")
    if not draft_text:
        draft_text = "\n".join(f"{k}: {v}" for k, v in sections.items())

    # Bước 4: lưu nháp awaiting_review, dừng chờ PM duyệt.
    report = {
        "id": "rpt-" + uuid.uuid4().hex[:8],
        "project_id": project_id,
        "status": "awaiting_review",
        "reviewer": None,
        "reject_reason": None,
        "draft": {"sections": sections, "text": draft_text},
        "evidence": evidence,
        "trace": trace,
        "created_at": _now(),
    }
    step("awaiting_review", "ok", f'report_id={report["id"]}')
    store.save(report)
    store.audit(report["id"], "created", actor, f"project={project_id}")
    return report


def _get_or_raise(store: ReportStore, report_id: str) -> dict:
    report = store.get(report_id)
    if report is None:
        raise NotFoundError(f"Không tìm thấy báo cáo {report_id}")
    return report


def approve_report(store: ReportStore, report_id: str, reviewer: str) -> dict:
    report = _get_or_raise(store, report_id)
    if report["status"] != "awaiting_review":
        store.audit(report_id, "approve_blocked", reviewer, f'status={report["status"]}')
        raise ConflictError(f'Chỉ duyệt được khi awaiting_review; hiện tại: {report["status"]}')
    report["status"] = "approved"
    report["reviewer"] = reviewer
    report["trace"].append({"step": "approve", "status": "ok", "detail": f"reviewer={reviewer}", "at": _now()})
    store.save(report)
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
    store.save(report)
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
    store.save(report)
    store.audit(report_id, "sent", actor, f'reviewer={report.get("reviewer")}')
    return report
