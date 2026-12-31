"""Test Patch 14+15: module giám sát/cảnh báo/quay lại bản cũ.

Module độc lập, thuần tính toán: test truyền dữ kiện giả đúng khuôn
hiện tại (metrics của ứng dụng, sự kiện triển khai của kho, số đếm
nhật ký) và đối chiếu mã cảnh báo/trạng thái sức khỏe/bản đích.
"""
from datetime import datetime, timedelta, timezone

import pytest

from app.services.monitoring import (
    MonitoringThresholds,
    build_rollback_plan,
    evaluate_alerts,
    evaluate_health,
    select_rollback_target,
    summarize_audit_counts,
    summarize_metrics,
    validate_rollback_request,
)

NOW = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)


def _event(event_id, event_type, status, *, commit="", days_ago=0,
           minutes_ago=0, version="Tuần 8"):
    made = NOW - timedelta(days=days_ago, minutes=minutes_ago)
    return {
        "id": event_id, "event_type": event_type, "status": status,
        "environment": "staging", "version": version,
        "commit_sha": commit, "branch": "week8",
        "created_at": made.isoformat(),
        "detail": "chi tiết nội bộ không được chép vào cảnh báo",
        "log_url": "https://example.invalid/log",
    }


def _healthy_events():
    return [
        _event(4, "restore_test", "success", days_ago=1),
        _event(3, "backup", "success", days_ago=1),
        _event(2, "deployment", "success", commit="bbb222",
               days_ago=1),
        _event(1, "deployment", "success", commit="aaa111",
               days_ago=2, version="Tuần 8 bản trước"),
    ]


def _codes(alerts):
    return [a["code"] for a in alerts]


def test_healthy_inputs_are_ok_without_alerts():
    health = evaluate_health(
        metrics={"requests": 100, "avg_latency_ms": 120.0,
                 "by_status": {"200": 98, "401": 2}},
        deployment_events=_healthy_events(),
        audit_counts={"success": 50, "blocked": 2, "failed": 0},
        jira_health=True, now=NOW)
    assert health["status"] == "ok"
    assert health["label"] == "Ổn định"
    assert health["alerts"] == []
    assert health["alert_counts"] == {
        "error": 0, "warning": 0, "total": 0}
    assert health["summary"]["jira_readonly"] == "ok"
    assert health["summary"]["latest_deployment"]["commit_sha"] \
        == "bbb222"
    # Không chép detail/log_url của sự kiện vào phần tóm tắt.
    assert "detail" not in health["summary"]["latest_backup"]
    assert "log_url" not in health["summary"]["latest_backup"]


def test_no_data_is_unknown_not_fake_green():
    health = evaluate_health(now=NOW)
    assert health["status"] == "unknown"
    assert _codes(health["alerts"]) == ["monitoring_no_data"]


def test_summarize_metrics_accepts_both_current_shapes():
    in_memory = summarize_metrics({
        "requests": 4, "total_latency_ms": 800.0,
        "by_status": {"200": 3, 500: 1}})
    assert in_memory["avg_latency_ms"] == 200.0
    assert in_memory["errors_5xx"] == 1
    assert in_memory["error_rate"] == 0.25
    from_api = summarize_metrics({
        "requests": 0, "avg_latency_ms": 0.0, "by_status": {}})
    assert from_api["requests"] == 0
    assert from_api["error_rate"] == 0.0
    # requests thiếu thì suy từ by_status; p95 ưu tiên hơn trung bình.
    with_p95 = summarize_metrics({
        "avg_latency_ms": 100.0, "p95_latency_ms": 2500.0,
        "by_status": {"200": 9, "404": 1}})
    assert with_p95["requests"] == 10
    assert with_p95["client_errors_4xx"] == 1
    assert with_p95["latency_basis"] == "p95"
    assert with_p95["latency_ms"] == 2500.0


def test_error_rate_thresholds_need_minimum_sample():
    # 1/2 lỗi = 50% nhưng chưa đủ mẫu: chỉ xét số lượng tuyệt đối,
    # 1 lỗi chưa chạm ngưỡng số lượng nên không cảnh báo tỷ lệ.
    small = evaluate_alerts(
        metrics={"requests": 2, "avg_latency_ms": 50.0,
                 "by_status": {"200": 1, "500": 1}},
        deployment_events=_healthy_events(), jira_health=True,
        now=NOW)
    assert "error_rate_critical" not in _codes(small)
    assert "server_errors_present" not in _codes(small)

    warning = evaluate_alerts(
        metrics={"requests": 100, "avg_latency_ms": 50.0,
                 "by_status": {"200": 94, "500": 6}},
        deployment_events=_healthy_events(), jira_health=True,
        now=NOW)
    assert "error_rate_high" in _codes(warning)
    assert "server_errors_present" in _codes(warning)

    critical = evaluate_alerts(
        metrics={"requests": 100, "avg_latency_ms": 50.0,
                 "by_status": {"200": 80, "503": 20}},
        deployment_events=_healthy_events(), jira_health=True,
        now=NOW)
    codes = _codes(critical)
    assert "error_rate_critical" in codes
    assert "server_errors_high" in codes
    # Mức nghiêm trọng xếp trước cảnh báo.
    levels = [a["level"] for a in critical]
    assert levels == sorted(levels, key=lambda x: x != "error")


def test_latency_thresholds_use_p95_when_present():
    avg_slow = evaluate_alerts(
        metrics={"requests": 10, "avg_latency_ms": 3500.0,
                 "by_status": {"200": 10}},
        deployment_events=_healthy_events(), jira_health=True,
        now=NOW)
    assert "latency_critical" in _codes(avg_slow)

    p95_slow = evaluate_alerts(
        metrics={"requests": 10, "avg_latency_ms": 100.0,
                 "p95_latency_ms": 1500.0, "by_status": {"200": 10}},
        deployment_events=_healthy_events(), jira_health=True,
        now=NOW)
    alert = next(a for a in p95_slow if a["code"] == "latency_high")
    assert "p95" in alert["message"]
    assert alert["value"] == 1500.0
    assert alert["threshold"] == 1000.0


def test_deployment_alerts_failed_running_stuck_missing():
    failed = _healthy_events()
    failed.insert(0, _event(5, "deployment", "failed",
                            commit="ccc333"))
    alerts = evaluate_alerts(
        deployment_events=failed, jira_health=True, now=NOW)
    assert "pipeline_red" in _codes(alerts)

    running = _healthy_events()
    running.insert(0, _event(5, "deployment", "running",
                             commit="ccc333", minutes_ago=10))
    alerts = evaluate_alerts(
        deployment_events=running, jira_health=True, now=NOW)
    assert "deployment_running" in _codes(alerts)

    stuck = _healthy_events()
    stuck.insert(0, _event(5, "deployment", "running",
                           commit="ccc333", minutes_ago=180))
    alerts = evaluate_alerts(
        deployment_events=stuck, jira_health=True, now=NOW)
    assert "deployment_stuck" in _codes(alerts)

    alerts = evaluate_alerts(
        deployment_events=[], jira_health=True, now=NOW)
    assert "no_deployment_recorded" in _codes(alerts)
    assert "no_backup" in _codes(alerts)


def test_backup_alerts_missing_failed_stale_and_restore():
    no_backup = [e for e in _healthy_events()
                 if e["event_type"] == "deployment"]
    alerts = evaluate_alerts(
        deployment_events=no_backup, jira_health=True, now=NOW)
    assert "no_backup" in _codes(alerts)
    assert "no_restore_test" not in _codes(alerts)

    failed = _healthy_events()
    failed.insert(0, _event(5, "backup", "failed"))
    alerts = evaluate_alerts(
        deployment_events=failed, jira_health=True, now=NOW)
    assert "backup_failed" in _codes(alerts)

    stale_warning = _healthy_events()
    stale_warning[1] = _event(3, "backup", "success", days_ago=8)
    alerts = evaluate_alerts(
        deployment_events=stale_warning, jira_health=True, now=NOW)
    alert = next(a for a in alerts if a["code"] == "backup_stale")
    assert alert["level"] == "warning"

    stale_critical = _healthy_events()
    stale_critical[1] = _event(3, "backup", "success", days_ago=20)
    alerts = evaluate_alerts(
        deployment_events=stale_critical, jira_health=True, now=NOW)
    alert = next(a for a in alerts if a["code"] == "backup_stale")
    assert alert["level"] == "error"

    no_restore = [e for e in _healthy_events()
                  if e["event_type"] != "restore_test"]
    alerts = evaluate_alerts(
        deployment_events=no_restore, jira_health=True, now=NOW)
    assert "no_restore_test" in _codes(alerts)

    restore_failed = _healthy_events()
    restore_failed.insert(0, _event(5, "restore_test", "failed"))
    alerts = evaluate_alerts(
        deployment_events=restore_failed, jira_health=True, now=NOW)
    assert "restore_test_failed" in _codes(alerts)


def test_jira_and_audit_count_alerts():
    alerts = evaluate_alerts(
        deployment_events=_healthy_events(), jira_health=False,
        audit_counts={"success": 10, "blocked": 25, "failed": 6,
                      "login_failed": 5, "access_denied": 12},
        now=NOW)
    codes = _codes(alerts)
    assert "jira_unavailable" in codes
    assert "audit_failed_present" in codes
    assert "audit_blocked_present" in codes
    assert "login_failed_high" in codes
    assert "access_denied_high" in codes

    critical = evaluate_alerts(
        deployment_events=_healthy_events(), jira_health="ok",
        audit_counts={"blocked": 60, "failed": 25}, now=NOW)
    assert "audit_failed_high" in _codes(critical)
    assert "audit_blocked_high" in _codes(critical)
    assert "jira_unavailable" not in _codes(critical)

    # Chưa kiểm tra Jira thì không cảnh báo, chỉ ghi unknown.
    health = evaluate_health(
        deployment_events=_healthy_events(), jira_health=None,
        now=NOW)
    assert health["summary"]["jira_readonly"] == "unknown"
    assert "jira_unavailable" not in _codes(health["alerts"])


def test_summarize_audit_counts_normalizes_shapes():
    summary = summarize_audit_counts({
        "success": 7, "blocked": "3", "failed": -2,
        "login_failed": 1, "access_denied": 2})
    assert summary == {
        "total": 10, "success": 7, "blocked": 3, "failed": 0,
        "login_failed": 1, "access_denied": 2}
    assert summarize_audit_counts(None)["total"] == 0


def test_health_status_aggregates_worst_alert():
    warning = evaluate_health(
        deployment_events=_healthy_events(), jira_health=False,
        now=NOW)
    assert warning["status"] == "warning"
    assert warning["label"] == "Cần chú ý"

    events = _healthy_events()
    events.insert(0, _event(5, "deployment", "failed",
                            commit="ccc333"))
    critical = evaluate_health(
        deployment_events=events, jira_health=False, now=NOW)
    assert critical["status"] == "critical"
    assert critical["label"] == "Nghiêm trọng"
    assert critical["alert_counts"]["error"] >= 1
    assert critical["thresholds"]["backup_warning_age_days"] == 7.0


def test_custom_thresholds_and_invalid_thresholds():
    strict = MonitoringThresholds(latency_warning_ms=100.0,
                                  latency_critical_ms=200.0)
    alerts = evaluate_alerts(
        metrics={"requests": 5, "avg_latency_ms": 150.0,
                 "by_status": {"200": 5}},
        deployment_events=_healthy_events(), jira_health=True,
        now=NOW, thresholds=strict)
    assert "latency_high" in _codes(alerts)
    with pytest.raises(ValueError):
        MonitoringThresholds(error_rate_warning=0.5,
                             error_rate_critical=0.1)
    with pytest.raises(ValueError):
        MonitoringThresholds(error_rate_warning=2.0,
                             error_rate_critical=2.0)


def test_select_rollback_target_skips_current_and_failures():
    events = [
        _event(1, "deployment", "success", commit="aaa111",
               days_ago=3),
        _event(5, "deployment", "failed", commit="ddd444"),
        _event(4, "deployment", "success", commit="ccc333",
               days_ago=1),
        _event(3, "deployment", "success", commit="bbb222",
               days_ago=2),
        _event(2, "backup", "success", commit="zzz999", days_ago=2),
    ]
    # Thứ tự truyền vào lộn xộn vẫn chọn đúng theo id mới nhất.
    target = select_rollback_target(events, current_commit="ccc333")
    assert target["commit_sha"] == "bbb222"
    assert "detail" not in target
    # Chưa biết bản đang chạy: mới nhất là bản hiện tại, chọn bản
    # thành công khác mã ngay trước đó.
    target = select_rollback_target(events, current_commit="chưa ghi")
    assert target["commit_sha"] == "bbb222"
    # Bản trùng mã commit bị bỏ qua.
    duplicated = events + [_event(6, "deployment", "success",
                                  commit="ccc333")]
    target = select_rollback_target(duplicated,
                                    current_commit="ccc333")
    assert target["commit_sha"] == "bbb222"
    # Chỉ có một bản thành công thì không có đích quay lại.
    assert select_rollback_target(
        [_event(1, "deployment", "success", commit="aaa111")],
        current_commit="aaa111") is None
    assert select_rollback_target([], current_commit="aaa111") is None


def test_validate_rollback_request_confirmation_rules():
    events = _healthy_events()
    ok = validate_rollback_request(
        confirm=True, reason="bản mới lỗi demo",
        deployment_events=events, current_commit="bbb222")
    assert ok["ok"] is True
    assert ok["errors"] == []
    assert ok["target"]["commit_sha"] == "aaa111"

    not_confirmed = validate_rollback_request(
        confirm=False, reason="bản mới lỗi",
        deployment_events=events, current_commit="bbb222")
    assert not_confirmed["ok"] is False
    assert _codes(not_confirmed["errors"]) == ["not_confirmed"]

    no_reason = validate_rollback_request(
        confirm=True, reason="  ",
        deployment_events=events, current_commit="bbb222")
    assert _codes(no_reason["errors"]) == ["reason_required"]

    no_target = validate_rollback_request(
        confirm=True, reason="bản mới lỗi",
        deployment_events=[], current_commit="bbb222")
    assert _codes(no_target["errors"]) == ["no_rollback_target"]
    assert no_target["target"] is None


def test_validate_rollback_second_approval_must_differ():
    events = _healthy_events()
    missing = validate_rollback_request(
        confirm=True, reason="bản mới lỗi",
        deployment_events=events, current_commit="bbb222",
        requested_by="admin", require_second_approval=True)
    assert _codes(missing["errors"]) == ["second_approval_required"]

    same_person = validate_rollback_request(
        confirm=True, reason="bản mới lỗi",
        deployment_events=events, current_commit="bbb222",
        requested_by="admin", approved_by="admin",
        require_second_approval=True)
    assert _codes(same_person["errors"]) == ["approver_must_differ"]

    approved = validate_rollback_request(
        confirm=True, reason="bản mới lỗi",
        deployment_events=events, current_commit="bbb222",
        requested_by="admin", approved_by="pm-alpha",
        require_second_approval=True)
    assert approved["ok"] is True


def test_build_rollback_plan_only_when_confirmed():
    plan = build_rollback_plan(
        confirm=True, reason="bản mới lỗi demo",
        deployment_events=_healthy_events(),
        current_commit="bbb222")
    assert plan["ok"] is True
    assert plan["status"] == "requested"
    assert plan["target"]["commit_sha"] == "aaa111"
    assert any("Redeploy" in text for text in plan["instructions"])
    assert any("aaa111" in text for text in plan["instructions"])

    blocked = build_rollback_plan(
        confirm=False, reason="bản mới lỗi",
        deployment_events=_healthy_events(),
        current_commit="bbb222")
    assert blocked["ok"] is False
    assert blocked["status"] == "blocked"
    assert blocked["instructions"] == []
