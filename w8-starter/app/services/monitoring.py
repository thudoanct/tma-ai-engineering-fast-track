"""Patch 14+15: giám sát sức khỏe, cảnh báo và chọn bản quay lại.

Module độc lập, chỉ tính toán trên dữ kiện được truyền vào:

- ``metrics``: nhận cả khuôn trong bộ nhớ của ứng dụng
  (``requests``/``total_latency_ms``/``by_status``) lẫn khuôn trả về
  của ``GET /metrics`` (``requests``/``avg_latency_ms``/``by_status``);
  nếu sau này có ``p95_latency_ms`` thì ưu tiên chỉ số đó cho cảnh báo
  độ trễ vì trung bình dễ bị che bởi nhiều yêu cầu nhanh.
- ``deployment_events``: danh sách sự kiện như kho triển khai trả về
  (``event_type`` deployment/backup/restore_test/rollback, ``status``,
  ``commit_sha``, ``created_at``...), thứ tự nào cũng được.
- ``audit_counts``: số đếm nhật ký theo kết quả (``success``/
  ``blocked``/``failed``) và/hoặc theo hành động cần theo dõi
  (``login_failed``, ``access_denied``) trong cửa sổ thời gian mà
  nơi gọi tự chọn.
- ``jira_health``: ``True``/``False``/``None`` (chưa kiểm tra) hoặc
  chuỗi ``"ok"``/``"unavailable"``/``"unknown"``.

Module không đọc/ghi kho, không gọi mạng và không tự triển khai:
nơi gọi lấy dữ kiện, gọi các hàm ở đây, rồi tự ghi nhật ký/thực hiện
quay lại bản cũ. Cảnh báo chỉ chứa số đo và mã bản triển khai, không
chép ``detail``/``log_url`` của sự kiện để tránh kéo theo nội dung
nhạy cảm vào trang giám sát.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

__all__ = [
    "DEFAULT_THRESHOLDS",
    "MonitoringThresholds",
    "build_rollback_plan",
    "evaluate_alerts",
    "evaluate_health",
    "select_rollback_target",
    "summarize_audit_counts",
    "summarize_metrics",
    "validate_rollback_request",
]

_UNKNOWN_COMMITS = {"", "chưa ghi", "unknown", "none", "null"}
_EVENT_PUBLIC_FIELDS = (
    "id", "event_type", "environment", "version", "commit_sha",
    "branch", "status", "created_at", "finished_at",
)


@dataclass(frozen=True)
class MonitoringThresholds:
    """Ngưỡng cảnh báo; nơi gọi có thể truyền bộ ngưỡng riêng.

    Tỷ lệ lỗi chỉ tính lỗi máy chủ 5xx (lỗi 4xx là phía người gọi,
    chỉ báo trong phần tóm tắt). Tỷ lệ chỉ xét khi đủ mẫu tối thiểu
    để một lỗi lẻ trên vài yêu cầu không thành cảnh báo tỷ lệ; số
    lỗi 5xx tuyệt đối vẫn có ngưỡng riêng.
    """

    error_rate_warning: float = 0.05
    error_rate_critical: float = 0.15
    min_requests_for_error_rate: int = 20
    server_error_warning_count: int = 3
    server_error_critical_count: int = 10
    latency_warning_ms: float = 1000.0
    latency_critical_ms: float = 3000.0
    backup_warning_age_days: float = 7.0
    backup_critical_age_days: float = 14.0
    deployment_running_warning_minutes: float = 60.0
    audit_failed_warning: int = 5
    audit_failed_critical: int = 20
    audit_blocked_warning: int = 20
    audit_blocked_critical: int = 50
    login_failed_warning: int = 5
    access_denied_warning: int = 10

    def __post_init__(self) -> None:
        pairs = (
            ("error_rate_warning", "error_rate_critical"),
            ("server_error_warning_count",
             "server_error_critical_count"),
            ("latency_warning_ms", "latency_critical_ms"),
            ("backup_warning_age_days", "backup_critical_age_days"),
            ("audit_failed_warning", "audit_failed_critical"),
            ("audit_blocked_warning", "audit_blocked_critical"),
        )
        for low, high in pairs:
            if getattr(self, low) < 0 or getattr(self, high) < getattr(
                    self, low):
                raise ValueError(
                    f"Ngưỡng {low}/{high} không hợp lệ: ngưỡng cảnh "
                    "báo phải không âm và không lớn hơn ngưỡng "
                    "nghiêm trọng.")
        if not 0 <= self.error_rate_warning <= 1 or not (
                0 <= self.error_rate_critical <= 1):
            raise ValueError("Ngưỡng tỷ lệ lỗi phải nằm trong 0..1.")
        if self.min_requests_for_error_rate < 1:
            raise ValueError("Số yêu cầu tối thiểu để xét tỷ lệ lỗi "
                             "phải từ 1 trở lên.")
        if self.deployment_running_warning_minutes < 0:
            raise ValueError("Ngưỡng thời gian triển khai đang chạy "
                             "không được âm.")
        if self.login_failed_warning < 0 or (
                self.access_denied_warning < 0):
            raise ValueError("Ngưỡng nhật ký không được âm.")


DEFAULT_THRESHOLDS = MonitoringThresholds()


def _non_negative_number(value: Any) -> float:
    if isinstance(value, bool) or value is None:
        return 0.0
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return number if number > 0 else 0.0


def _non_negative_int(value: Any) -> int:
    return int(_non_negative_number(value))


def _parse_time(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(
                value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _now_or_default(now: datetime | str | None) -> datetime:
    parsed = _parse_time(now)
    return parsed or datetime.now(timezone.utc)


def summarize_metrics(metrics: Mapping[str, Any] | None) -> dict:
    """Chuẩn hóa chỉ số yêu cầu/độ trễ từ hai khuôn đang dùng."""
    data = metrics or {}
    by_status_raw = data.get("by_status") or {}
    by_status: dict[str, int] = {}
    if isinstance(by_status_raw, Mapping):
        for status, count in by_status_raw.items():
            by_status[str(status)] = _non_negative_int(count)
    counted = sum(by_status.values())
    requests = _non_negative_int(data.get("requests")) or counted
    errors_5xx = sum(
        count for status, count in by_status.items()
        if status.isdigit() and 500 <= int(status) <= 599)
    client_errors_4xx = sum(
        count for status, count in by_status.items()
        if status.isdigit() and 400 <= int(status) <= 499)
    if data.get("avg_latency_ms") is not None:
        avg_latency = _non_negative_number(data.get("avg_latency_ms"))
    elif requests:
        avg_latency = _non_negative_number(
            data.get("total_latency_ms")) / requests
    else:
        avg_latency = 0.0
    p95 = data.get("p95_latency_ms")
    p95_latency = (_non_negative_number(p95)
                   if p95 is not None else None)
    return {
        "requests": requests,
        "by_status": by_status,
        "errors_5xx": errors_5xx,
        "client_errors_4xx": client_errors_4xx,
        "error_rate": round(errors_5xx / requests, 4) if requests else 0.0,
        "client_error_rate": (
            round(client_errors_4xx / requests, 4) if requests else 0.0),
        "avg_latency_ms": round(avg_latency, 1),
        "p95_latency_ms": (round(p95_latency, 1)
                           if p95_latency is not None else None),
        # Căn cứ xét độ trễ: p95 nếu có, không thì trung bình.
        "latency_basis": "p95" if p95_latency is not None else "avg",
        "latency_ms": round(
            p95_latency if p95_latency is not None else avg_latency, 1),
    }


def summarize_audit_counts(
        audit_counts: Mapping[str, Any] | None) -> dict:
    """Chuẩn hóa số đếm nhật ký theo kết quả và hành động nhạy cảm."""
    data = audit_counts or {}

    def pick(*keys: str) -> int:
        for key in keys:
            if key in data:
                return _non_negative_int(data.get(key))
        return 0

    success = pick("success", "succeeded", "ok")
    blocked = pick("blocked")
    failed = pick("failed", "failure", "error")
    total = pick("total") or (success + blocked + failed)
    return {
        "total": total,
        "success": success,
        "blocked": blocked,
        "failed": failed,
        "login_failed": pick("login_failed"),
        "access_denied": pick("access_denied", "denied"),
    }


def _sorted_events(
        events: Iterable[Mapping[str, Any]] | None) -> list[dict]:
    """Sự kiện mới nhất trước: ưu tiên id, rồi thời gian tạo.

    Kho hiện tại đã trả mới nhất trước, nhưng module không dựa vào
    điều đó để nơi gọi truyền danh sách theo thứ tự nào cũng đúng.
    """
    items = [dict(e) for e in (events or []) if isinstance(e, Mapping)]

    def key(item: dict) -> tuple:
        event_id = item.get("id")
        numeric_id = (event_id if isinstance(event_id, (int, float))
                      and not isinstance(event_id, bool) else -1)
        created = _parse_time(item.get("created_at"))
        stamp = created.timestamp() if created else 0.0
        return (numeric_id, stamp)

    # sort ổn định: sự kiện không có id/thời gian giữ nguyên thứ tự
    # nơi gọi truyền vào (kho trả mới nhất trước).
    return sorted(items, key=key, reverse=True)


def _public_event(event: Mapping[str, Any] | None) -> dict | None:
    if not event:
        return None
    return {field: event.get(field) for field in _EVENT_PUBLIC_FIELDS
            if event.get(field) is not None}


def _latest(events: list[dict], event_type: str) -> dict | None:
    return next((e for e in events
                 if e.get("event_type") == event_type), None)


def _jira_state(jira_health: Any) -> str:
    if jira_health is True:
        return "ok"
    if jira_health is False:
        return "unavailable"
    if isinstance(jira_health, str):
        lowered = jira_health.strip().lower()
        if lowered in ("ok", "healthy", "up"):
            return "ok"
        if lowered in ("unavailable", "down", "error", "failed"):
            return "unavailable"
    return "unknown"


def _alert(level: str, code: str, message: str,
           value: Any = None, threshold: Any = None) -> dict:
    alert = {"level": level, "code": code, "message": message}
    if value is not None:
        alert["value"] = value
    if threshold is not None:
        alert["threshold"] = threshold
    return alert


def evaluate_alerts(
        *, metrics: Mapping[str, Any] | None = None,
        deployment_events: Iterable[Mapping[str, Any]] | None = None,
        audit_counts: Mapping[str, Any] | None = None,
        jira_health: Any = None,
        now: datetime | str | None = None,
        thresholds: MonitoringThresholds = DEFAULT_THRESHOLDS,
) -> list[dict]:
    """Đánh giá cảnh báo từ chỉ số, triển khai/sao lưu, nhật ký, Jira.

    Mỗi cảnh báo gồm ``level`` (``warning``/``error``), ``code`` ổn
    định để giao diện/test đối chiếu, ``message`` tiếng Việt kèm
    việc cần làm, và ``value``/``threshold`` khi là ngưỡng số. Danh
    sách xếp mức nghiêm trọng trước, trong cùng mức giữ thứ tự xét:
    lỗi máy chủ, độ trễ, triển khai, sao lưu, Jira, nhật ký.
    """
    checked_at = _now_or_default(now)
    alerts: list[dict] = []
    summary = summarize_metrics(metrics)

    # --- Lỗi máy chủ 5xx: theo số lượng và theo tỷ lệ khi đủ mẫu.
    errors = summary["errors_5xx"]
    if errors >= thresholds.server_error_critical_count and errors:
        alerts.append(_alert(
            "error", "server_errors_high",
            f"Đã có {errors} lỗi máy chủ 5xx; xem log theo mã truy "
            "vết và cân nhắc quay lại bản cũ nếu lỗi bắt đầu sau "
            "lượt triển khai gần nhất.",
            errors, thresholds.server_error_critical_count))
    elif errors >= thresholds.server_error_warning_count and errors:
        alerts.append(_alert(
            "warning", "server_errors_present",
            f"Đã có {errors} lỗi máy chủ 5xx; xem log theo mã truy "
            "vết để tìm nguyên nhân.",
            errors, thresholds.server_error_warning_count))
    if summary["requests"] >= thresholds.min_requests_for_error_rate:
        rate = summary["error_rate"]
        if rate >= thresholds.error_rate_critical and rate:
            alerts.append(_alert(
                "error", "error_rate_critical",
                f"Tỷ lệ lỗi máy chủ {rate:.1%} vượt ngưỡng nghiêm "
                f"trọng {thresholds.error_rate_critical:.0%}; xử lý "
                "ngay hoặc quay lại bản cũ.",
                rate, thresholds.error_rate_critical))
        elif rate >= thresholds.error_rate_warning and rate:
            alerts.append(_alert(
                "warning", "error_rate_high",
                f"Tỷ lệ lỗi máy chủ {rate:.1%} vượt ngưỡng cảnh báo "
                f"{thresholds.error_rate_warning:.0%}; theo dõi log "
                "và chỉ số theo mã truy vết.",
                rate, thresholds.error_rate_warning))

    # --- Độ trễ (p95 nếu có, không thì trung bình).
    latency = summary["latency_ms"]
    basis = "p95" if summary["latency_basis"] == "p95" else "trung bình"
    if summary["requests"] and latency >= thresholds.latency_critical_ms \
            and latency:
        alerts.append(_alert(
            "error", "latency_critical",
            f"Độ trễ {basis} {latency:.0f} ms vượt ngưỡng nghiêm "
            f"trọng {thresholds.latency_critical_ms:.0f} ms; kiểm "
            "tra kho dữ liệu, Jira và model.",
            latency, thresholds.latency_critical_ms))
    elif summary["requests"] and latency >= thresholds.latency_warning_ms \
            and latency:
        alerts.append(_alert(
            "warning", "latency_high",
            f"Độ trễ {basis} {latency:.0f} ms vượt ngưỡng cảnh báo "
            f"{thresholds.latency_warning_ms:.0f} ms; kiểm tra kho "
            "dữ liệu, Jira và model.",
            latency, thresholds.latency_warning_ms))

    events = _sorted_events(deployment_events)

    # --- Triển khai gần nhất.
    deploy = _latest(events, "deployment")
    if deploy is None:
        alerts.append(_alert(
            "warning", "no_deployment_recorded",
            "Chưa có sự kiện triển khai nào được ghi; chưa chứng "
            "minh được bản đang chạy đến từ dây chuyền CI/CD."))
    elif deploy.get("status") == "failed":
        alerts.append(_alert(
            "error", "pipeline_red",
            "Lượt triển khai gần nhất thất bại (dây chuyền đỏ); "
            "staging giữ bản cũ, xem log CI."))
    elif deploy.get("status") == "running":
        started = _parse_time(deploy.get("created_at"))
        age_minutes = ((checked_at - started).total_seconds() / 60
                       if started else None)
        if age_minutes is not None and age_minutes >= (
                thresholds.deployment_running_warning_minutes):
            alerts.append(_alert(
                "error", "deployment_stuck",
                f"Lượt triển khai đã chạy {age_minutes:.0f} phút "
                "chưa xong; kiểm tra dây chuyền CI/CD có bị treo "
                "không.",
                round(age_minutes, 1),
                thresholds.deployment_running_warning_minutes))
        else:
            alerts.append(_alert(
                "warning", "deployment_running",
                "Một lượt triển khai đang chạy; chờ kết quả và kiểm "
                "tra sức khỏe sau triển khai."))

    # --- Sao lưu và khôi phục thử.
    backup = _latest(events, "backup")
    if backup is None:
        alerts.append(_alert(
            "warning", "no_backup",
            "Chưa có bản sao lưu nào được ghi; bấm Sao lưu ngay và "
            "bật sao lưu tự động của nhà cung cấp cơ sở dữ liệu."))
    elif backup.get("status") == "failed":
        alerts.append(_alert(
            "error", "backup_failed",
            "Lượt sao lưu gần nhất thất bại; kiểm tra kho và chạy "
            "sao lưu lại."))
    else:
        made = _parse_time(backup.get("created_at"))
        if made is None:
            alerts.append(_alert(
                "warning", "backup_time_unknown",
                "Bản sao lưu gần nhất không có thời gian hợp lệ; "
                "chạy sao lưu lại để có mốc kiểm chứng."))
        else:
            age_days = (checked_at - made).total_seconds() / 86400
            if age_days < 0:
                alerts.append(_alert(
                    "warning", "backup_time_in_future",
                    "Thời gian bản sao lưu gần nhất nằm ở tương lai; "
                    "kiểm tra đồng hồ máy chủ và ghi lại sao lưu.",
                    round(age_days, 2)))
            elif age_days >= thresholds.backup_critical_age_days:
                alerts.append(_alert(
                    "error", "backup_stale",
                    f"Bản sao lưu gần nhất đã {age_days:.0f} ngày, "
                    "quá ngưỡng nghiêm trọng "
                    f"{thresholds.backup_critical_age_days:.0f} ngày; "
                    "sao lưu ngay.",
                    round(age_days, 2),
                    thresholds.backup_critical_age_days))
            elif age_days >= thresholds.backup_warning_age_days:
                alerts.append(_alert(
                    "warning", "backup_stale",
                    f"Bản sao lưu gần nhất đã {age_days:.0f} ngày, "
                    "quá ngưỡng cảnh báo "
                    f"{thresholds.backup_warning_age_days:.0f} ngày.",
                    round(age_days, 2),
                    thresholds.backup_warning_age_days))
        restore = _latest(events, "restore_test")
        if restore is None:
            alerts.append(_alert(
                "warning", "no_restore_test",
                "Đã có sao lưu nhưng chưa ghi lượt khôi phục thử; "
                "sao lưu chỉ có giá trị khi khôi phục thử thành "
                "công."))
        elif restore.get("status") == "failed":
            alerts.append(_alert(
                "error", "restore_test_failed",
                "Lượt khôi phục thử gần nhất thất bại; bản sao lưu "
                "chưa dùng được, kiểm tra và sao lưu lại."))

    # --- Jira chỉ đọc.
    if _jira_state(jira_health) == "unavailable":
        alerts.append(_alert(
            "warning", "jira_unavailable",
            "Mock Jira chỉ đọc không phản hồi; báo cáo mới sẽ ghi "
            "thiếu bằng chứng Jira."))

    # --- Nhật ký: việc thất bại/bị chặn và dấu hiệu dò quyền.
    audit = summarize_audit_counts(audit_counts)
    if audit["failed"] >= thresholds.audit_failed_critical \
            and audit["failed"]:
        alerts.append(_alert(
            "error", "audit_failed_high",
            f"Nhật ký ghi {audit['failed']} việc thất bại trong cửa "
            "sổ theo dõi; lọc nhật ký theo kết quả failed để xử lý.",
            audit["failed"], thresholds.audit_failed_critical))
    elif audit["failed"] >= thresholds.audit_failed_warning \
            and audit["failed"]:
        alerts.append(_alert(
            "warning", "audit_failed_present",
            f"Nhật ký ghi {audit['failed']} việc thất bại trong cửa "
            "sổ theo dõi; lọc nhật ký theo kết quả failed để xem.",
            audit["failed"], thresholds.audit_failed_warning))
    if audit["blocked"] >= thresholds.audit_blocked_critical \
            and audit["blocked"]:
        alerts.append(_alert(
            "error", "audit_blocked_high",
            f"Nhật ký ghi {audit['blocked']} việc bị chặn; kiểm tra "
            "có ai đang thử vượt quyền hoặc quy trình đang kẹt không.",
            audit["blocked"], thresholds.audit_blocked_critical))
    elif audit["blocked"] >= thresholds.audit_blocked_warning \
            and audit["blocked"]:
        alerts.append(_alert(
            "warning", "audit_blocked_present",
            f"Nhật ký ghi {audit['blocked']} việc bị chặn; lọc nhật "
            "ký theo kết quả blocked để xem nguyên nhân.",
            audit["blocked"], thresholds.audit_blocked_warning))
    if audit["login_failed"] >= thresholds.login_failed_warning \
            and audit["login_failed"]:
        alerts.append(_alert(
            "warning", "login_failed_high",
            f"Có {audit['login_failed']} lượt đăng nhập thất bại; "
            "kiểm tra tài khoản bị dò mật khẩu và khóa đăng nhập.",
            audit["login_failed"], thresholds.login_failed_warning))
    if audit["access_denied"] >= thresholds.access_denied_warning \
            and audit["access_denied"]:
        alerts.append(_alert(
            "warning", "access_denied_high",
            f"Có {audit['access_denied']} lượt bị từ chối truy cập; "
            "kiểm tra phân quyền và dấu hiệu thử vượt quyền.",
            audit["access_denied"], thresholds.access_denied_warning))

    severity = {"error": 0, "warning": 1}
    return sorted(alerts, key=lambda a: severity.get(a["level"], 2))


def evaluate_health(
        *, metrics: Mapping[str, Any] | None = None,
        deployment_events: Iterable[Mapping[str, Any]] | None = None,
        audit_counts: Mapping[str, Any] | None = None,
        jira_health: Any = None,
        now: datetime | str | None = None,
        thresholds: MonitoringThresholds = DEFAULT_THRESHOLDS,
) -> dict:
    """Gộp cảnh báo thành trạng thái sức khỏe cho trang giám sát.

    ``status`` là ``critical`` khi có cảnh báo ``error``,
    ``warning`` khi chỉ có cảnh báo ``warning``, ``ok`` khi không
    có cảnh báo nào. Chưa truyền dữ kiện gì cả thì ``unknown`` kèm
    cảnh báo thiếu dữ kiện, không báo xanh giả.
    """
    checked_at = _now_or_default(now)
    has_data = any(value is not None for value in (
        metrics, deployment_events, audit_counts, jira_health))
    events = _sorted_events(deployment_events)
    if has_data:
        alerts = evaluate_alerts(
            metrics=metrics, deployment_events=events,
            audit_counts=audit_counts, jira_health=jira_health,
            now=checked_at, thresholds=thresholds)
    else:
        alerts = [_alert(
            "warning", "monitoring_no_data",
            "Chưa có dữ kiện giám sát nào được truyền vào; chưa kết "
            "luận được hệ thống khỏe.")]
    if not has_data:
        status, label = "unknown", "Chưa đủ dữ kiện"
    elif any(a["level"] == "error" for a in alerts):
        status, label = "critical", "Nghiêm trọng"
    elif alerts:
        status, label = "warning", "Cần chú ý"
    else:
        status, label = "ok", "Ổn định"
    return {
        "status": status,
        "label": label,
        "checked_at": checked_at.isoformat(),
        "alerts": alerts,
        "alert_counts": {
            "error": sum(1 for a in alerts if a["level"] == "error"),
            "warning": sum(1 for a in alerts
                           if a["level"] == "warning"),
            "total": len(alerts),
        },
        "summary": {
            "metrics": summarize_metrics(metrics),
            "audit_counts": summarize_audit_counts(audit_counts),
            "jira_readonly": _jira_state(jira_health),
            "latest_deployment": _public_event(
                _latest(events, "deployment")),
            "latest_backup": _public_event(_latest(events, "backup")),
            "latest_restore_test": _public_event(
                _latest(events, "restore_test")),
        },
        "thresholds": asdict(thresholds),
    }


def select_rollback_target(
        deployment_events: Iterable[Mapping[str, Any]] | None,
        current_commit: str | None = None) -> dict | None:
    """Chọn bản triển khai thành công gần nhất khác bản đang chạy.

    Bỏ qua lượt thất bại/đang chạy, sự kiện không phải triển khai và
    bản trùng mã commit. Khi chưa biết commit đang chạy (trống hoặc
    "chưa ghi"), coi lượt thành công mới nhất là bản đang chạy và
    chọn bản thành công khác mã ngay trước đó. Trả ``None`` khi
    không có bản đích; kết quả chỉ gồm trường công khai của sự kiện.
    """
    successes = [
        e for e in _sorted_events(deployment_events)
        if e.get("event_type") == "deployment"
        and e.get("status") == "success"
        and str(e.get("commit_sha") or "").strip().lower()
        not in _UNKNOWN_COMMITS]
    if not successes:
        return None
    current = str(current_commit or "").strip()
    if current.lower() in _UNKNOWN_COMMITS:
        current = str(successes[0].get("commit_sha") or "").strip()
    seen = {current}
    for event in successes:
        commit = str(event.get("commit_sha") or "").strip()
        if commit in seen:
            continue
        return _public_event(event)
    return None


def validate_rollback_request(
        *, confirm: Any, reason: Any,
        deployment_events: Iterable[Mapping[str, Any]] | None,
        current_commit: str | None = None,
        requested_by: str | None = None,
        approved_by: str | None = None,
        require_second_approval: bool = False) -> dict:
    """Kiểm xác nhận quay lại bản cũ trước khi nơi gọi ghi yêu cầu.

    Điều kiện: ``confirm`` đúng ``True``, lý do từ 3 ký tự sau khi
    cắt khoảng trắng (cùng quy tắc khuôn yêu cầu hiện tại), có bản
    đích để quay lại; nếu bật duyệt hai người thì người duyệt phải
    có mặt và khác người yêu cầu. Trả ``ok``, danh sách ``errors``
    (``code``/``message``) và ``target`` đã chọn (nếu có) để nơi gọi
    tự quyết mã HTTP/ghi nhật ký, module không tự triển khai.
    """
    errors: list[dict] = []
    if confirm is not True:
        errors.append({
            "code": "not_confirmed",
            "message": "Chưa xác nhận quay lại bản cũ."})
    clean_reason = str(reason or "").strip()
    if len(clean_reason) < 3:
        errors.append({
            "code": "reason_required",
            "message": "Lý do quay lại bản cũ không được để trống."})
    target = select_rollback_target(deployment_events, current_commit)
    if target is None:
        errors.append({
            "code": "no_rollback_target",
            "message": "Chưa có bản triển khai thành công trước đó "
                       "được ghi để quay lại."})
    if require_second_approval:
        requester = str(requested_by or "").strip()
        approver = str(approved_by or "").strip()
        if not approver:
            errors.append({
                "code": "second_approval_required",
                "message": "Quay lại bản cũ cần người thứ hai duyệt."})
        elif requester and approver == requester:
            errors.append({
                "code": "approver_must_differ",
                "message": "Người duyệt quay lại bản cũ phải khác "
                           "người yêu cầu."})
    return {
        "ok": not errors,
        "errors": errors,
        "target": target,
        "reason": clean_reason,
        "requested_by": (str(requested_by).strip()
                         if requested_by else None),
        "approved_by": (str(approved_by).strip()
                        if approved_by else None),
        "require_second_approval": bool(require_second_approval),
    }


def build_rollback_plan(
        *, confirm: Any, reason: Any,
        deployment_events: Iterable[Mapping[str, Any]] | None,
        current_commit: str | None = None,
        requested_by: str | None = None,
        approved_by: str | None = None,
        require_second_approval: bool = False,
        branch: str = "week8") -> dict:
    """Dựng kế hoạch quay lại bản cũ sau khi kiểm xác nhận đạt.

    Ứng dụng không giữ khóa nhà cung cấp nên kế hoạch chỉ gồm bản
    đích và lệnh nguyên văn cho quản trị thực hiện, trạng thái
    ``requested`` (đã ghi yêu cầu), không báo đã triển khai giả.
    Kiểm xác nhận không đạt thì trả ``ok=False`` kèm lỗi, không có
    lệnh nào để chạy nhầm.
    """
    check = validate_rollback_request(
        confirm=confirm, reason=reason,
        deployment_events=deployment_events,
        current_commit=current_commit, requested_by=requested_by,
        approved_by=approved_by,
        require_second_approval=require_second_approval)
    if not check["ok"]:
        return {**check, "status": "blocked", "instructions": []}
    target = check["target"]
    commit = str(target.get("commit_sha") or "")
    short = commit[:12]
    return {
        **check,
        "status": "requested",
        "instructions": [
            "Railway: mở service app > Deployments > chọn bản "
            f"commit {short} > Redeploy.",
            "Hoặc GitHub: tạo commit hoàn tác (revert) trên "
            f"branch {branch} rồi push để CI kiểm tra và deploy lại.",
            "Sau đó mở /health và trang Triển khai kiểm tra phiên "
            "bản/commit, rồi ghi sự kiện triển khai mới.",
        ],
        "detail": "Đã kiểm xác nhận và chọn bản đích. Ứng dụng "
                  "không tự deploy thay quản trị.",
    }
