"""Sao lưu / khôi phục thử kho báo cáo từ dòng lệnh (Patch 08).

Dùng cùng kho với ứng dụng: DATABASE_URL (PostgreSQL) nếu có, không
thì file SQLite REPORTS_DB/reports.db. Sao lưu không chứa mật khẩu
hay băm mã làm mới.

Chạy trong w8-starter:
  python scripts/backup_restore.py backup --out sao-luu.json
  python scripts/backup_restore.py restore-test --in sao-luu.json
Khôi phục thử nạp báo cáo vào kho tạm và đếm đối chiếu; không ghi
đè kho đang chạy. Khôi phục thật lên staging: dùng sao lưu của nhà
cung cấp PostgreSQL (Railway) theo README_W8.md.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.security import redact  # noqa: E402
from app.services.workflow import ReportStore  # noqa: E402

TABLES = ("reports", "audit_log", "report_comments", "report_schedules",
          "user_overrides", "deployment_events")


def open_store() -> ReportStore:
    url = os.getenv("DATABASE_URL", "").strip()
    if url:
        return ReportStore(database_url=url)
    return ReportStore(os.getenv("REPORTS_DB", "reports.db"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    backup = sub.add_parser("backup")
    backup.add_argument("--out", default="sao-luu.json")
    restore = sub.add_parser("restore-test")
    restore.add_argument("--in", dest="infile", required=True)
    args = parser.parse_args()

    if args.command == "backup":
        started = time.monotonic()
        snapshot = redact(open_store().backup_snapshot())
        payload = json.dumps(snapshot, ensure_ascii=False, sort_keys=True)
        Path(args.out).write_text(payload, encoding="utf-8")
        checksum = hashlib.sha256(payload.encode()).hexdigest()
        print(f"Đã sao lưu {args.out}: counts={snapshot['counts']} "
              f"sha256={checksum} "
              f"thời gian {round(time.monotonic() - started, 3)}s")
        return 0

    started = time.monotonic()
    snapshot = json.loads(Path(args.infile).read_text(encoding="utf-8"))
    if snapshot.get("format") != "ai-delivery-backup-v1":
        print("File sao lưu sai khuôn ai-delivery-backup-v1.")
        return 2
    tables = snapshot.get("tables") or {}
    restored = {name: len(tables.get(name) or []) for name in TABLES}
    with tempfile.TemporaryDirectory() as tmp:
        probe = ReportStore(Path(tmp) / "restore-probe.db")
        for row in tables.get("reports") or []:
            report = dict(row)
            for field in ("draft", "evidence", "trace"):
                if isinstance(report.get(field), str):
                    report[field] = json.loads(report[field])
            probe.save(report)
        _rows, total = probe.query_reports(
            ["ALPHA", "BETA", "GAMMA"], page=1, page_size=1)
    ok = total == restored["reports"]
    print(f"Khôi phục thử {'ĐẠT' if ok else 'KHÔNG ĐẠT'}: "
          f"counts={restored} đọc lại báo cáo={total} "
          f"thời gian {round(time.monotonic() - started, 3)}s; "
          "kho đang chạy không bị ghi đè.")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
