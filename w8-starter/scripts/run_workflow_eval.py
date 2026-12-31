"""Chạy 10 workflow case Tuần 6 giữ nguyên ở Tuần 7 bằng bản giả, ghi reports/w8_workflow_results.json.

Kit không có gold cho Tuần 6 nên 10 case này tự thiết kế theo
GIAI-THICH-TUAN-6.txt (case 8-10 là 3 lỗi gài). Eval dùng Jira/LLM giả
nên không tốn API và lặp lại được; demo thật trên /docs mới gọi model thật.
"""
from __future__ import annotations

import json
import sys
import tempfile
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.jira_client import JiraUnavailable
from app.services.workflow import (
    ConflictError,
    ReportStore,
    approve_report,
    create_report,
    reject_report,
    send_report,
    submit_report,
)

TODAY = date(2026, 11, 20)


class FakeJira:
    def get_sprint_issues(self, project_key, sprint_id, allowed_project):
        return [
            {"issue_key": f"{project_key}-102", "status": "In Progress", "assignee": "An",
             "due_date": "2026-11-17", "blocker": None},
            {"issue_key": f"{project_key}-103", "status": "Blocked", "assignee": "Chi",
             "due_date": "2026-11-17", "blocker": "Awaiting API contract"},
        ]


class DownJira:
    def get_sprint_issues(self, *a):
        raise JiraUnavailable("connection refused")


def make_manifest(root: Path) -> Path:
    docs = root / "data" / "documents"
    docs.mkdir(parents=True)
    entries = []
    for pid, doc in [("ALPHA", "REQ-01"), ("BETA", "REQ-02"), ("GAMMA", "REQ-03")]:
        (docs / f"{doc}.md").write_text(f"UAT sign-off. Risk for {pid}.", encoding="utf-8")
        entries.append({"doc_id": doc, "project_id": pid, "title": pid,
                        "path": f"data/documents/{doc}.md", "uat": "2026-11-20", "risk": "r"})
    m = docs / "manifest.json"
    m.write_text(json.dumps(entries), encoding="utf-8")
    return m


def run() -> list[dict]:
    results = []
    # ignore_cleanup_errors: Windows giữ file eval.db mở nên xóa thư mục
    # tạm có thể lỗi WinError 32 dù kết quả đã ghi xong.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        root = Path(tmp)
        manifest = make_manifest(root)
        store = ReportStore(root / "eval.db")
        def llm_ok(ev):
            return "LLM draft"

        def create(project, allowed=None, jira=None, llm_fn=None, manifest_path=None):
            # Patch 03: người tạo pm-alpha, người duyệt pm-alpha-2.
            return create_report(store, project_id=project, allowed_project=allowed or project,
                                 today=TODAY, jira=jira or FakeJira(),
                                 llm_fn=llm_fn or llm_ok,
                                 manifest_path=manifest_path or manifest,
                                 actor="pm-alpha")

        def record(case_id, name, ok, detail, failure=False, send_gated=None):
            results.append({"case_id": case_id, "name": name, "success": bool(ok),
                            "detail": detail, "injected_failure": failure,
                            "send_gated": send_gated})

        # 1-3: ba project bình thường, duyệt rồi gửi.
        for i, pid in enumerate(["ALPHA", "BETA", "GAMMA"], start=1):
            r = create(pid)
            submit_report(store, r["id"], "pm-alpha")
            approve_report(store, r["id"], "pm-alpha-2")
            sent = send_report(store, r["id"])
            ok = sent["status"] == "sent" and len(r["trace"]) >= 3
            record(i, f"{pid} bình thường: duyệt rồi gửi", ok, f'status={sent["status"]}', send_gated=True)

        # 4: PM từ chối -> gửi bị chặn.
        r = create("ALPHA")
        submit_report(store, r["id"], "pm-alpha")
        reject_report(store, r["id"], "pm-alpha-2", "chưa đạt")
        try:
            send_report(store, r["id"])
            record(4, "PM từ chối, gửi bị chặn", False, "gửi được", send_gated=False)
        except ConflictError:
            record(4, "PM từ chối, gửi bị chặn", True, "409 sau reject", send_gated=True)

        # 5: gửi trước khi duyệt -> chặn.
        r = create("ALPHA")
        try:
            send_report(store, r["id"])
            record(5, "Gửi trước duyệt bị chặn", False, "gửi được", send_gated=False)
        except ConflictError:
            record(5, "Gửi trước duyệt bị chặn", True, "409 khi draft chưa submit/chưa duyệt", send_gated=True)

        # 6: duyệt/gửi hai lần -> lần hai chặn.
        r = create("ALPHA")
        submit_report(store, r["id"], "pm-alpha")
        approve_report(store, r["id"], "pm-alpha-2")
        send_report(store, r["id"])
        try:
            send_report(store, r["id"])
            record(6, "Gửi hai lần bị chặn", False, "gửi trùng", send_gated=False)
        except ConflictError:
            record(6, "Gửi hai lần bị chặn", True, "409 lần hai", send_gated=True)

        # 7: trái quyền -> chặn, không lộ dữ kiện.
        try:
            create("BETA", allowed="ALPHA")
            record(7, "Trái quyền bị chặn", False, "tạo được báo cáo BETA", send_gated=False)
        except PermissionError:
            record(7, "Trái quyền bị chặn", True, "403, không lộ dữ kiện BETA", send_gated=True)

        # 8: mock Jira tắt -> nháp ghi missing, không bịa issue.
        r = create("ALPHA", jira=DownJira())
        ok = "jira_unavailable" in r["draft"]["sections"]["missing"] and "ALPHA-103" not in r["draft"]["text"]
        record(8, "Lỗi gài: Jira tắt", ok, "missing Jira evidence", failure=True)

        # 9: tài liệu thiếu -> nháp ghi missing, không citation bịa.
        r = create("ALPHA", manifest_path=root / "nope" / "manifest.json")
        ok = "Thiếu bằng chứng tài liệu" in r["draft"]["sections"]["missing"]
        record(9, "Lỗi gài: tài liệu thiếu", ok, "missing docs evidence", failure=True)

        # 10: LLM lỗi -> template Python, workflow không sập, chưa gửi.
        def boom(ev):
            raise RuntimeError("OpenAI down")
        r = create("ALPHA", llm_fn=boom)
        ok = r["status"] == "draft" and "template Python" in r["draft"]["sections"]["missing"]
        record(10, "Lỗi gài: LLM lỗi", ok, "template fallback, draft chờ submit", failure=True)

    return results


def main():
    results = run()
    out = Path(__file__).resolve().parents[1] / "reports" / "w8_workflow_results.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    passed = sum(r["success"] for r in results)
    print(f"Workflow cases: {passed}/{len(results)} success -> {out}")


if __name__ == "__main__":
    main()
