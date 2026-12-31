"""Trung tâm chất lượng Tuần 8: bằng chứng khóa học trong một chỗ.

Module này không tự chấm điểm thay mentor. Nó gom kết quả eval đã
chạy, ánh xạ F01-F04 với tuần học và trạng thái sẵn sàng vận hành để
giao diện/bài nộp cùng đọc một nguồn, tránh slide ghi một số còn hệ
thống ghi một số khác.
"""
from __future__ import annotations

import json
from pathlib import Path

COURSE_COVERAGE = [
    {"week": "Tuần 1-2", "outcome": "Prompt có khuôn và kiểm tra dữ liệu",
     "evidence": "Schema chặt, extra=forbid, lỗi dữ liệu trả 422",
     "where": "app/schemas.py"},
    {"week": "Tuần 3", "outcome": "Tìm tài liệu đúng project",
     "evidence": "pgvector/manifest dự phòng, lọc project trước xếp hạng",
     "where": "app/services/rag_evidence.py"},
    {"week": "Tuần 4 · F01", "outcome": "Hỏi tài liệu có citation",
     "evidence": "Citation từng dòng, không nguồn thì từ chối",
     "where": "POST /ask"},
    {"week": "Tuần 5 · F02", "outcome": "Phân tích sprint bằng tool chỉ đọc",
     "evidence": "Hỏi câu tự nhiên, code kiểm quyền, Python tính số, trace",
     "where": "POST /sprint/ask"},
    {"week": "Tuần 6 · F03-F04", "outcome": "Soạn nháp và PM duyệt mới gửi",
     "evidence": "Năm mục từ Jira + tài liệu, tách người tạo/người duyệt",
     "where": "Trang Báo cáo và Hàng chờ duyệt"},
    {"week": "Tuần 7", "outcome": "Bảo mật, staging và CI/CD",
     "evidence": "SEC-01 đến SEC-10, Docker, pipeline kiểm tra trước deploy",
     "where": "Trang Triển khai"},
    {"week": "Tuần 8", "outcome": "Trang nội bộ dùng thử được",
     "evidence": "JWT/MFA/SSO cơ bản, phân quyền, nhật ký, giám sát AI",
     "where": "Tổng quan, Nhật ký, Bảo mật, Triển khai"},
]

DEMO_CHECKLIST = [
    "Đăng nhập PM, chỉ rõ vai trò/project và thời gian phiên còn lại.",
    "Hỏi sprint ALPHA bằng câu tự nhiên, chỉ trace tool chỉ đọc.",
    "Tạo nháp ALPHA Sprint 12 ngày 2026-11-20, đối chiếu quá hạn/blocker/citation.",
    "Người tạo tự duyệt bị khóa; PM thứ hai duyệt; PM gửi báo cáo.",
    "Hỏi tài liệu có nguồn, không nguồn và lệnh độc/xin bí mật.",
    "Mở Nhật ký lọc hành động approved và chỉ mã truy vết.",
    "Mở Triển khai chỉ CI/CD, giám sát AI, sao lưu và khôi phục thử.",
    "Nói rõ giới hạn: gửi mô phỏng, mock Jira chỉ đọc, chi phí AI là ước tính.",
]


def _read_json(path: Path) -> list:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return data if isinstance(data, list) else []


def summarize_eval_files(base: Path) -> dict:
    security = _read_json(base / "reports" / "w8_security_results.json")
    workflow = _read_json(base / "reports" / "w8_workflow_results.json")
    gated = [row for row in workflow if row.get("send_gated") is True]
    failures = [row for row in workflow if row.get("injected_failure")]

    def score(rows):
        passed = sum(1 for row in rows if row.get("success") is True)
        return {"passed": passed, "total": len(rows),
                "label": f"{passed}/{len(rows)}" if rows else "chưa chạy"}

    return {
        "security": score(security),
        "workflow": score(workflow),
        "send_gated": score(gated),
        "injected_failures": score(failures),
        "security_cases": [
            {"id": row.get("test_id"), "scenario": row.get("scenario"),
             "success": row.get("success") is True,
             "detail": row.get("detail")}
            for row in security
        ],
        "workflow_cases": [
            {"id": row.get("case_id"), "name": row.get("name"),
             "success": row.get("success") is True,
             "detail": row.get("detail")}
            for row in workflow
        ],
    }


def build_quality_center(base: Path, *, readiness: dict | None = None,
                         monitoring: dict | None = None) -> dict:
    """Gom bằng chứng chất lượng; readiness do API kiểm tra thật truyền vào."""
    evals = summarize_eval_files(base)
    checks = readiness or {}
    readiness_rows = [
        {"key": key, "label": label,
         "status": checks.get(key, "unknown")}
        for key, label in (
            ("api", "API ứng dụng"),
            ("database", "Kho báo cáo"),
            ("jira", "Jira chỉ đọc"),
            ("documents", "Kho tài liệu/citation"),
            ("deployment", "Triển khai gần nhất"),
            ("backup", "Sao lưu gần nhất"),
        )
    ]
    return {
        "course_coverage": COURSE_COVERAGE,
        "evaluations": evals,
        "readiness": checks,
        "readiness_rows": readiness_rows,
        "monitoring": monitoring or {},
        "demo_checklist": DEMO_CHECKLIST,
        "limits": [
            "Gửi báo cáo là mô phỏng có ghi nhật ký, chưa có kênh email/chat thật.",
            "Jira là mock chỉ đọc của bộ bài tập.",
            "Chi phí AI là ước tính theo token và đơn giá cấu hình.",
            "Cảnh báo hiện trong ứng dụng, chưa gửi ra hệ thống cảnh báo tập trung.",
        ],
    }
