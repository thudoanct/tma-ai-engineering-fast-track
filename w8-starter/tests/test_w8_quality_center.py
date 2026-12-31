"""Trung tâm chất lượng gom đúng bằng chứng eval và ánh xạ khóa học."""
from pathlib import Path

from app.services.quality import build_quality_center, summarize_eval_files

BASE = Path(__file__).resolve().parents[1]


def test_eval_summary_matches_saved_results():
    summary = summarize_eval_files(BASE)
    assert summary["security"]["label"] == "10/10"
    assert summary["workflow"]["label"] == "10/10"
    assert summary["send_gated"]["label"] == "7/7"
    assert summary["injected_failures"]["label"] == "3/3"


def test_quality_center_covers_f01_to_f04_and_demo_limits():
    center = build_quality_center(
        BASE, readiness={"api": "ok", "database": "ok", "jira": "ok"})
    outcomes = " ".join(row["outcome"] for row in center["course_coverage"])
    assert "citation" in outcomes
    assert "tool chỉ đọc" in outcomes
    assert "PM duyệt" in outcomes
    assert center["readiness"][0]["status"] == "ok"
    assert any("gửi mô phỏng" in item.lower()
               for item in center["demo_checklist"])
    assert any("mock" in item.lower() for item in center["limits"])
