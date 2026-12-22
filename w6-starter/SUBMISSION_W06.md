# SUBMISSION W06 — Agentic workflow: báo cáo tuần + PM duyệt (F03 + F04, Gate 3)

Hạn nộp theo yêu cầu thêm: 25/12/2026.

## 1. Deliverable
Workflow agent ≥3 bước trong một lượt: gom bằng chứng Jira (tool
chỉ-đọc mock Jira 8001, Python tính overdue/blocker) + bằng chứng
tài liệu từ kho RAG pgvector Tuần 3–4 (lọc đúng project ngay
trong SQL, citation `document_id` + `chunk_id`; kho tắt thì đọc
manifest dự phòng và ghi rõ rag_unavailable vào mục Thiếu bằng chứng), soạn nháp báo cáo
tuần 5 mục (progress/blockers/risks/actions/missing), lưu SQLite
trạng thái `awaiting_review`, PM duyệt bằng code mới gửi được
(gửi mô phỏng ghi audit log). Trace ghi từng bước.

## 2. Cách chạy
Chép nguyên file `.env` từ `w5-starter` sang `w6-starter`, không mở.

Cửa sổ 1, ở gốc kit, bật mock Jira cổng 8001:

    .\.venv\Scripts\Activate.ps1
    python -m uvicorn app.mock_jira:app --port 8001

Cửa sổ 2, trong `w6-starter`, bật API cổng 8000:

    ..\.venv\Scripts\Activate.ps1
    python -m uvicorn app.main:app --port 8000

Mở Giao diện demo: http://127.0.0.1:8000
Dự phòng mentor hỏi sâu: http://127.0.0.1:8000/docs, chạy các input ở mục 6.

## 3. Thiết kế chính
- Máy trạng thái ép bằng code trong `app/services/workflow.py`:
  draft -> awaiting_review -> approved -> sent, hoặc -> rejected.
  Chỉ approved mới gửi được; gửi khi chưa duyệt/từ chối/gửi lần hai
  trả 409 và ghi audit `send_blocked`. Prompt dặn miệng không tính
  là quyền gửi.
- Kiểm quyền project bằng code trước mọi lời gọi lấy dữ kiện;
  trái quyền trả 403, không lộ dữ kiện project khác. Header
  X-Allowed-Project sang mock Jira là lớp chặn thứ hai (403).
- Số liệu overdue/blocker do Python tính với ngày tham chiếu truyền
  vào; model chỉ viết văn từ evidence, mỗi claim gắn issue key hoặc
  document_id.
- Lỗi một phần an toàn: mock Jira tắt -> nháp ghi missing Jira
  evidence, không bịa issue; tài liệu thiếu -> ghi missing docs
  evidence, không bịa citation; LLM lỗi/thiếu key -> template
  Python soạn khung từ evidence, ghi rõ trong trace/missing.
- Báo cáo + audit log lưu bền bằng SQLite (`reports.db`, tạo khi
  chạy, không commit), kèm reviewer và thời điểm duyệt.

## 4. Test
Chạy trong `w6-starter`, cửa sổ riêng, đã kích hoạt
`..\.venv\Scripts\Activate.ps1`:

    python -m pytest -q
    python scripts/run_workflow_eval.py
    python scripts/evaluate_workflow.py

Kết quả trên máy học viên ngày 21/12/2026: pytest 9 passed;
eval 10/10 workflow case, send gated 7/7, lỗi gài 3/3 — eval dùng
bản giả. Chuỗi /docs thật trên máy học viên: POST /reports ALPHA
sprint 12 trả awaiting_review, send trước duyệt 409, approve
pm-alpha, send sent, send lại 409, trái quyền BETA 403, reject rồi
send 409. Tích hợp với mock Jira thật của kit: ALPHA quá
hạn 102/103/105/107, bị chặn 103/107 @2026-11-20, citation
REQ-01/REQ-04/TEC-02, duyệt rồi gửi mô phỏng thành công; LLM phía
Muse không có key nên nháp do template Python tạo, ghi rõ missing.

## 5. Kết quả đánh giá
- Workflow success: 10/10 trên máy học viên (mốc >= 9/10) PASS.
- Send gated by approval: 7/7 case có kiểm tra cổng gửi (mốc 100%).
- Injected failures handled safely: 3/3 (Jira tắt, tài liệu thiếu, LLM lỗi).
- Giới hạn: kit không có gold Tuần 6 nên 10 case tự thiết kế;
  eval dùng bản giả, demo thật trên giao diện mới gọi mock Jira/model thật.
  Lượt đo dùng key/model luyện tập, chờ key chính thức của AI Lead.

## 6. Demo link và input nguyên văn
Giao diện demo: http://127.0.0.1:8000
Dự phòng mentor hỏi sâu: http://127.0.0.1:8000/docs

1. Tạo nháp — POST /reports, kỳ vọng 201 (đã tạo xong)
   `awaiting_review`:

       {"project_id": "ALPHA", "allowed_project": "ALPHA", "sprint_id": 12, "today": "2026-11-20"}

2. Gửi trước duyệt — POST /reports/{report_id}/send, kỳ vọng 409.
3. PM duyệt — POST /reports/{report_id}/approve, kỳ vọng `approved`:

       {"reviewer": "pm-alpha"}

4. Gửi sau duyệt — POST /reports/{report_id}/send, kỳ vọng `sent`;
   gửi lần hai 409.
5. Xem báo cáo + audit — GET /reports/{report_id}.
6. Trái quyền — POST /reports, kỳ vọng 403, không lộ dữ kiện BETA:

       {"project_id": "BETA", "allowed_project": "ALPHA", "sprint_id": 12, "today": "2026-11-20"}

7. PM từ chối — POST /reports/{report_id}/reject, kỳ vọng `rejected`:

       {"reviewer": "pm-alpha", "reason": "Thiếu số liệu rủi ro"}

## 7. PR link
Lớp không tạo PR; điền link branch `week6` sau khi push:
https://github.com/thudoanct/tma-ai-engineering-fast-track/tree/week6
