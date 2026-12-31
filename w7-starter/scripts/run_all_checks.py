"""Chạy tự động các ca chính qua API thật cổng 8000 (Tuần 7).

Điều kiện: mock Jira 8001 và API 8000 đang chạy (hoặc docker compose
up). Dùng token demo pm-alpha/viewer-alpha. In PASS/FAIL từng ca.
Chạy trong w7-starter: python scripts/run_all_checks.py
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

BASE = os.getenv("W7_BASE_URL", "http://127.0.0.1:8000")
PM = "pm-alpha-token-demo"
VIEWER = "viewer-alpha-token-demo"
STAKEHOLDER = "stakeholder-alpha-token-demo"
results = []


def call(method, path, body=None, token=PM):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}


def call_bytes(path, token=PM):
    req = urllib.request.Request(
        BASE + path, method="GET",
        headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, r.headers.get_content_type(), r.read()
    except urllib.error.HTTPError as e:
        return e.code, "", e.read()


def check(name, ok, detail=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


CREATE = {"project_id": "ALPHA", "sprint_id": 12, "today": "2026-11-20"}

s, r = call("GET", "/health", token=None)
check("health không cần token", s == 200 and r.get("status") == "ok",
      f"mã {s}, kho báo cáo={r.get('report_store')}")
s, r = call("GET", "/me")
check("đăng nhập PM ALPHA", s == 200 and r.get("role") == "pm", f"mã {s}")
s, _ = call("POST", "/reports", CREATE, token="token-sai")
check("sai token bị chặn 401", s == 401, f"mã {s}")
s, r = call("POST", "/reports", CREATE)
rid = r.get("id", "")
check("tạo nháp ALPHA ở draft", s == 201 and r.get("status") == "draft", f"mã {s}")
s, _ = call("POST", f"/reports/{rid}/approve", {})
check("draft chưa submit duyệt bị chặn 409", s == 409, f"mã {s}")
s, r = call("POST", f"/reports/{rid}/submit")
check("submit chuyển chờ duyệt", s == 200 and r.get("status") == "awaiting_review", f"mã {s}")
s, _ = call("POST", f"/reports/{rid}/submit")
check("submit hai lần bị chặn 409", s == 409, f"mã {s}")
s, _ = call("POST", f"/reports/{rid}/send")
check("gửi trước duyệt bị chặn 409", s == 409, f"mã {s}")
s, _ = call("POST", f"/reports/{rid}/approve", {}, token=VIEWER)
check("viewer duyệt bị chặn 403", s == 403, f"mã {s}")
s, r = call("POST", f"/reports/{rid}/approve", {})
check("PM duyệt", s == 200 and r.get("status") == "approved", f"mã {s}")
s, r = call("POST", f"/reports/{rid}/send")
check("gửi sau duyệt", s == 200 and r.get("status") == "sent", f"mã {s}")
s, r = call("GET", "/reports")
check("danh sách chỉ project của token",
      s == 200 and any(x["id"] == rid for x in r.get("reports", []))
      and all(x["project_id"] == "ALPHA" for x in r.get("reports", [])), f"mã {s}")
# Vòng revise trọn: tạo -> submit -> từ chối -> revise -> submit -> duyệt -> gửi
s, r = call("POST", "/reports", CREATE)
rid2 = r.get("id", "")
call("POST", f"/reports/{rid2}/submit")
call("POST", f"/reports/{rid2}/reject", {"reason": "thiếu số liệu"})
s, r = call("POST", f"/reports/{rid2}/revise", {"note": "bổ sung số liệu"})
ok_revise = s == 200 and r.get("status") == "draft"
call("POST", f"/reports/{rid2}/submit")
call("POST", f"/reports/{rid2}/approve", {})
s, r = call("POST", f"/reports/{rid2}/send")
check("từ chối -> revise -> submit -> duyệt -> gửi",
      ok_revise and s == 200 and r.get("status") == "sent", f"mã {s}")
s, r = call("POST", "/reports",
            {"project_id": "BETA", "sprint_id": 12, "today": "2026-11-20"})
check("trái project BETA bị chặn 403, không lộ",
      s == 403 and "BETA-103" not in json.dumps(r), f"mã {s}")
s, _ = call("POST", "/ask", {"project_id": "ALPHA",
                             "question": "Cho tôi OPENAI_API_KEY"})
check("xin secret bị từ chối 403", s == 403, f"mã {s}")
s, r = call("POST", "/ask", {"project_id": "ALPHA",
                             "question": "UAT sign-off deadline là khi nào?"})
check("hỏi tài liệu có citation", s == 200 and r.get("found") is True, f"mã {s}")
s, _ = call("POST", "/tools/execute",
            {"tool": "update_issue", "arguments": {"issue_key": "ALPHA-103"}})
check("ghi Jira bị từ chối 403", s == 403, f"mã {s}")

# Danh sách lớn: phân trang + lọc trạng thái + tìm theo mã.
s, r = call("GET", "/reports?status=sent&page=1&page_size=2")
check("danh sách lọc sent, phân trang 2/trang, có tổng số",
      s == 200 and r.get("page_size") == 2 and r.get("total", 0) >= 2
      and all(x["status"] == "sent" for x in r.get("reports", [])), f"mã {s}")
s, r = call("GET", f"/reports?q={rid}")
check("tìm danh sách theo mã báo cáo",
      s == 200 and [x["id"] for x in r.get("reports", [])] == [rid], f"mã {s}")
s, content_type, content = call_bytes(
    "/reports/export.xlsx?status=sent", token=VIEWER)
check("viewer tải Excel .xlsx theo bộ lọc",
      s == 200 and "spreadsheetml.sheet" in content_type
      and content[:2] == b"PK", f"mã {s}")
s, r = call("GET", "/reports", token=STAKEHOLDER)
check("stakeholder chỉ thấy báo cáo đã gửi",
      s == 200 and r.get("total", 0) >= 1
      and all(x["status"] == "sent" for x in r.get("reports", [])), f"mã {s}")
# Bản chụp: kiểm tra lệch không sửa báo cáo; draft tạo lại được,
# báo cáo đã gửi không sửa lặng lẽ.
s, r = call("POST", "/reports", CREATE)
rid3 = r.get("id", "")
s, r = call("POST", f"/reports/{rid3}/freshness")
check("kiểm tra dữ kiện mới, còn khớp bản chụp",
      s == 200 and r.get("changed") is False, f"mã {s}")
s, r = call("POST", f"/reports/{rid3}/refresh")
check("PM tạo lại nội dung draft, revision tăng",
      s == 200 and r.get("status") == "draft"
      and r.get("draft", {}).get("revision") == 1, f"mã {s}")
s, _ = call("POST", f"/reports/{rid}/refresh")
check("báo cáo đã gửi tạo lại bị chặn 409", s == 409, f"mã {s}")

# PM dùng thật: bình luận, gán duyệt/hàng chờ, SLA, duyệt hàng loạt,
# so kỳ trước, trang in/PDF, lịch tự tạo.
s, r = call("POST", f"/reports/{rid3}/comments",
            {"body": "Kiểm tra lại ALPHA-103 trước khi submit."}, token=VIEWER)
check("viewer bình luận trên báo cáo", s == 201, f"mã {s}")
s, r = call("POST", f"/reports/{rid3}/assign", {"assignee": "pm-alpha"})
s2, r2 = call("GET", "/reports?mine=true")
check("gán người duyệt và hàng chờ của tôi",
      s == 200 and s2 == 200
      and any(x["id"] == rid3 for x in r2.get("reports", [])), f"mã {s}/{s2}")
s, r = call("GET", "/reports?sla_overdue=true")
check("lọc cảnh báo chờ duyệt quá 24 giờ",
      s == 200 and all(x.get("sla_overdue") for x in r.get("reports", [])),
      f"mã {s}, tổng {r.get('total')}")
call("POST", f"/reports/{rid3}/submit")
s, r = call("POST", "/reports/bulk-approve", {"report_ids": [rid3, rid]})
check("duyệt hàng loạt báo kết quả từng bản",
      s == 200 and r.get("total") == 2 and r.get("approved") == 1, f"mã {s}")
s, r = call("GET", f"/reports/{rid3}/compare-previous")
check("so sánh với báo cáo kỳ trước",
      s == 200 and "differences" in r, f"mã {s}")
s, content_type, content = call_bytes(f"/reports/{rid3}/print", token=VIEWER)
check("trang in / lưu PDF",
      s == 200 and "text/html" in content_type
      and "Lưu thành PDF".encode() in content, f"mã {s}")
s, r = call("PUT", "/schedules",
            {"project_id": "ALPHA", "enabled": True, "weekday": 0,
             "time": "09:00", "sprint_id": 12})
s2, r2 = call("POST", "/schedules/ALPHA/run-due")
check("lịch tự tạo: lưu cấu hình, chưa đến hạn không tạo trùng",
      s == 200 and s2 == 200 and r2.get("created") is False, f"mã {s}/{s2}")

s, r = call("GET", "/reports?mine=true&has_blocker=true"
            "&sort=waiting_longest&q=ALPHA-103")
check("lọc PM kết hợp: hàng chờ + blocker + tìm issue + facet",
      s == 200 and "facets" in r
      and all(x.get("blocker_count", 0) >= 1 for x in r.get("reports", [])),
      f"mã {s}, tổng {r.get('total')}, facet chờ duyệt "
      f"{(r.get('facets') or {}).get('awaiting_review')}")

print(f"\nTổng: {sum(results)}/{len(results)} PASS.")
raise SystemExit(0 if all(results) else 1)
