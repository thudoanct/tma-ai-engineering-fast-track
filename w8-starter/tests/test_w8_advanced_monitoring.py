"""Giám sát nâng cao: nhật ký hệ thống/AI, cache, độ trễ, cảnh báo."""
import tests.test_w7_security as w7


def test_advanced_monitoring_ai_system_and_audit_metadata(tmp_path, manifest):
    client = w7.make_client(tmp_path, manifest)
    headers = {**w7.PM, "User-Agent": "TrinhDuyetKiemThu/1.0"}
    created = client.post("/reports", json=w7.CREATE, headers=headers)
    assert created.status_code == 201, created.text
    rid = created.json()["id"]
    assert client.post(f"/reports/{rid}/submit", headers=headers).status_code == 200
    answered = client.post(
        "/ask", headers=headers,
        json={"project_id": "ALPHA", "question": "UAT sign-off deadline?"})
    assert answered.status_code == 200 and answered.json()["citations"]
    no_source = client.post(
        "/ask", headers=headers,
        json={"project_id": "ALPHA", "question": "quantum banana spaceship?"})
    assert no_source.status_code == 200
    assert no_source.json()["found"] is False
    assert client.get("/khong-ton-tai", headers=headers).status_code == 404

    audit = client.get("/audit-logs", headers=headers).json()["entries"]
    changed = next(e for e in audit if e["action"] == "report_state_changed")
    assert changed["metadata"]["before"]["status"] == "draft"
    assert changed["metadata"]["after"]["status"] == "awaiting_review"
    assert changed["metadata"]["user_agent"] == "TrinhDuyetKiemThu/1.0"
    assert changed["metadata"]["client_ip"]
    assert changed["metadata"]["duration_ms"] is not None
    blocked = next(e for e in audit if e["action"] == "ask_no_source")
    assert "Không có nguồn" in blocked["metadata"]["reason"]

    events = client.get("/system-events", headers=headers)
    assert events.status_code == 200, events.text
    http_error = next(e for e in events.json()["entries"]
                      if e["event"] == "http_error")
    assert http_error["request_id"]
    assert http_error["metadata"]["client_ip"]

    first = client.get("/monitoring", headers=headers).json()
    second = client.get("/monitoring", headers=headers).json()
    advanced = second["advanced"]
    assert advanced["ai"]["calls"] >= 3
    assert advanced["ai"]["citation_answers"] >= 2
    assert advanced["ai"]["no_citation_answers"] >= 1
    assert advanced["ai"]["no_citation_rate"] > 0
    assert advanced["features"]
    assert any(f["feature"] == "/ask" for f in advanced["features"])
    assert advanced["system_events"]["warnings"] >= 1
    assert advanced["cache"]["hits"] >= 1
    assert first["advanced"]["cache"]["misses"] >= 1
    assert client.get("/system-events", headers=w7.VIEWER).status_code == 403


def test_advanced_monitoring_ui_labels():
    from pathlib import Path
    html = (Path(__file__).resolve().parents[1] / "app" / "static"
            / "index.html").read_text(encoding="utf-8")
    for label in ("Sự cố hệ thống", "Chi phí ước tính",
                  "Không citation", "Độ trễ từng chức năng"):
        assert label in html, label
