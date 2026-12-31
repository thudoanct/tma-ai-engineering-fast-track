"""Test Patch 09: hành trình trọn, hiệu năng danh sách lớn, truy cập."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from tests.test_w7_security import CREATE, make_client, manifest  # noqa: F401
import tests.test_w7_security as w7

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")


def test_patch09_full_journey_login_to_sent_audit_export(
        tmp_path, manifest):
    client = make_client(tmp_path, manifest)
    rid = client.post("/reports", json=CREATE, headers=w7.PM).json()["id"]
    assert client.post(f"/reports/{rid}/submit",
                       headers=w7.PM).status_code == 200
    assert client.post(f"/reports/{rid}/send",
                       headers=w7.PM).status_code == 409
    assert client.post(f"/reports/{rid}/approve", headers=w7.PM2,
                       json={}).status_code == 200
    sent = client.post(f"/reports/{rid}/send", headers=w7.PM)
    assert sent.status_code == 200 and sent.json()["status"] == "sent"
    # Bên liên quan xem bản đã gửi; nhật ký truy vết đủ vòng đời.
    assert client.get(f"/reports/{rid}",
                      headers=w7.STAKEHOLDER).status_code == 200
    admin = w7.login_headers(client, "admin")
    entries = client.get(f"/audit-logs?q={rid}",
                         headers=admin).json()["entries"]
    actions = [e["action"] for e in entries]
    for expected in ("created", "submitted", "send_blocked",
                     "approved", "sent"):
        assert expected in actions
    assert all(e["request_id"] for e in entries)
    xlsx = client.get("/reports/export.xlsx?status=sent", headers=w7.PM)
    assert xlsx.status_code == 200 and xlsx.content[:2] == b"PK"


def test_patch09_large_list_filter_facet_export_performance(
        tmp_path, manifest):
    client = make_client(tmp_path, manifest)
    store = client.app.state.store
    # Nạp thẳng 3000 báo cáo vào kho giả lập kho lớn.
    draft = json.dumps({"sections": {}, "created_by": "pm-alpha",
                        "assignee": "pm-alpha-2", "revision": 0})
    evidence = json.dumps({"sprint_id": 12, "analysis": {
        "blockers": [{"issue_key": "ALPHA-103"}], "overdue": []},
        "missing": [], "docs": []})
    rows = []
    for i in range(3000):
        status = ("awaiting_review" if i % 3 == 0 else
                  "sent" if i % 3 == 1 else "draft")
        rows.append((f"rpt-perf{i:05d}", "ALPHA", status, None, None,
                     draft, evidence, "[]",
                     f"2026-11-{(i % 28) + 1:02d}T00:00:00+00:00",
                     "2026-11-20T00:00:00+00:00"))
    with store._conn() as conn:
        conn.executemany(
            "INSERT INTO reports VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
        conn.executemany(
            "INSERT INTO audit_log(report_id, action, actor, detail, at, "
            "project_id, result, request_id) VALUES (?,?,?,?,?,?,?,?)",
            [(f"rpt-perf{i:05d}", "created", "pm-alpha", "project=ALPHA",
              "2026-11-20T00:00:00+00:00", "ALPHA", "success",
              f"trace{i}") for i in range(3000)])

    started = time.monotonic()
    body = client.get(
        "/reports?status=awaiting_review&has_blocker=true"
        "&reviewer=pm-alpha-2&page=2&page_size=20",
        headers=w7.PM).json()
    list_seconds = time.monotonic() - started
    assert body["total"] == 1000 and len(body["reports"]) == 20
    assert body["facets"]["awaiting_review"] == 1000
    assert list_seconds < 2.0, f"danh sách lớn chậm: {list_seconds:.2f}s"

    started = time.monotonic()
    logs = client.get("/audit-logs?actor=pm-alpha&page_size=50",
                      headers=w7.login_headers(client, "admin")).json()
    audit_seconds = time.monotonic() - started
    assert logs["total"] >= 3000 and len(logs["entries"]) == 50
    assert audit_seconds < 2.0, f"nhật ký lớn chậm: {audit_seconds:.2f}s"

    started = time.monotonic()
    xlsx = client.get("/reports/export.xlsx?status=sent", headers=w7.PM)
    export_seconds = time.monotonic() - started
    assert xlsx.status_code == 200 and xlsx.content[:2] == b"PK"
    assert export_seconds < 5.0, f"Excel chậm: {export_seconds:.2f}s"
    print(f"\nHiệu năng kho 3000: danh sách {list_seconds:.3f}s, "
          f"nhật ký {audit_seconds:.3f}s, Excel {export_seconds:.3f}s")


def test_patch09_accessibility_keyboard_labels_contrast_errors():
    # Bàn phím: nút thật, Enter gửi, bỏ qua điều hướng, focus rõ.
    assert 'class="skip-link"' in HTML
    assert "button:focus-visible" in HTML
    assert "prefers-reduced-motion" in HTML
    assert '$("commentBody").addEventListener("keydown"' in HTML
    assert '$("loginPassword").addEventListener("keydown"' in HTML
    # Nhãn: mọi ô nhập chính có label for= hoặc aria-label.
    for field in ("loginUsername", "loginPassword", "project", "sprint",
                  "filterStatus", "filterQ", "assignee", "reason",
                  "askQuestion", "adminUser", "adminReason", "logActor",
                  "logAction", "logQ", "deployReason", "commentBody"):
        assert f'for="{field}"' in HTML, field
    assert 'aria-label="Chọn báo cáo' in HTML
    assert 'aria-current", "page"' in HTML
    assert 'aria-expanded' in HTML
    # Thông báo lỗi đọc được, không chỉ dựa vào màu.
    assert 'role="alert"' in HTML and 'aria-live="polite"' in HTML
    assert "Bị chặn" in HTML and "Thành công" in HTML
    assert '<th scope="col">' in HTML
    # Hồi quy: scope trong chuỗi JS nháy kép phải được thoát.
    assert '<th scope=\\"col\\">Tên đăng nhập' in HTML
    # Tương phản chữ phụ đã đậm hơn bản cũ.
    assert "--muted:#526579" in HTML


def test_patch09_backup_restore_cli(tmp_path, manifest):
    client = make_client(tmp_path, manifest)
    client.post("/reports", json=CREATE, headers=w7.PM)
    out = tmp_path / "sao-luu.json"
    env = {**os.environ, "REPORTS_DB": str(tmp_path / "reports.db")}
    env.pop("DATABASE_URL", None)
    backup = subprocess.run(
        [sys.executable, "scripts/backup_restore.py", "backup",
         "--out", str(out)], cwd=ROOT, env=env,
        capture_output=True, text=True, timeout=60)
    assert backup.returncode == 0, backup.stdout + backup.stderr
    assert "sha256=" in backup.stdout
    restore = subprocess.run(
        [sys.executable, "scripts/backup_restore.py", "restore-test",
         "--in", str(out)], cwd=ROOT, env=env,
        capture_output=True, text=True, timeout=60)
    assert restore.returncode == 0, restore.stdout + restore.stderr
    assert "ĐẠT" in restore.stdout
