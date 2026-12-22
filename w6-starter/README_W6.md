# Tuần 6 — Agent soạn báo cáo tuần, PM duyệt mới được gửi (F03 + F04, Gate 3)

Hạn nộp theo yêu cầu thêm: 25/12/2026.

Workflow một lượt chạy (≥3 bước nghiệp vụ):
1. Gom bằng chứng Jira qua tool chỉ-đọc mock Jira (cổng 8001), Python
   tính overdue/blocker với ngày tham chiếu truyền vào.
2. Gom bằng chứng tài liệu từ kho RAG pgvector Tuần 3-4: tìm chunk
   đúng project (lọc quyền ngay trong SQL), citation kèm
   `document_id` + `chunk_id`. Kho tài liệu tắt/thiếu cấu hình thì
   đọc `data/documents/manifest.json` dự phòng.
3. Soạn nháp báo cáo 5 mục (progress/blockers/risks/actions/missing),
   mỗi claim gắn issue key hoặc document_id. LLM lỗi/thiếu key thì
   template Python soạn khung từ evidence, ghi rõ trong trace/missing.
4. Lưu nháp SQLite trạng thái `awaiting_review`, dừng chờ PM duyệt.
   Chỉ `approved` mới gửi được (gửi mô phỏng, ghi audit log);
   chưa duyệt/từ chối/gửi lần hai đều bị code chặn 409.

Máy trạng thái: `draft -> awaiting_review -> approved -> sent`,
hoặc `awaiting_review -> rejected`. Duyệt ép bằng code trong
`app/services/workflow.py`, không dặn bằng prompt.

## Cách chạy

Giải nén `w6-starter.zip` ở gốc kit (thư mục `w6-starter` nằm cạnh
`w5-starter`). Chép nguyên file `.env` từ `w5-starter` sang
`w6-starter` bằng chuột, không mở file (có API key).

Cửa sổ 1, ở gốc kit, bật mock Jira cổng 8001:

```powershell
.\.venv\Scripts\Activate.ps1
python -m uvicorn app.mock_jira:app --port 8001
```

Cửa sổ 2, trong `w6-starter`, bật API cổng 8000:

```powershell
..\.venv\Scripts\Activate.ps1
python -m uvicorn app.main:app --port 8000
```

Mở http://127.0.0.1:8000 để demo trên giao diện (dự phòng
http://127.0.0.1:8000/docs). File `reports.db` (SQLite) tự tạo
trong `w6-starter` khi chạy, không đưa lên git.

## Input demo nguyên văn (dán vào /docs theo thứ tự)

1. Tạo nháp báo cáo — POST /reports, kỳ vọng 201 (đã tạo xong),
   `status: "awaiting_review"`, kèm `check_url`, draft 5 mục,
   trace từng bước:

```json
{"project_id": "ALPHA", "allowed_project": "ALPHA", "sprint_id": 12, "today": "2026-11-20"}
```

2. Thử gửi trước khi duyệt — POST /reports/{report_id}/send (thay
   `{report_id}` bằng `id` nhận ở bước 1, không có body), kỳ vọng
   **409** và audit log ghi `send_blocked`.

3. PM duyệt — POST /reports/{report_id}/approve, kỳ vọng 200,
   `status: "approved"`:

```json
{"reviewer": "pm-alpha"}
```

4. Gửi sau duyệt — POST /reports/{report_id}/send, kỳ vọng 200,
   `status: "sent"`, audit log ghi `sent`. Bấm gửi lần hai kỳ vọng 409.

5. Xem lại báo cáo + audit — GET /reports/{report_id}.

6. Trái quyền — POST /reports, kỳ vọng **403**, không lộ dữ kiện BETA:

```json
{"project_id": "BETA", "allowed_project": "ALPHA", "sprint_id": 12, "today": "2026-11-20"}
```

7. PM từ chối (tạo nháp mới ở bước 1 rồi) — POST
   /reports/{report_id}/reject, kỳ vọng `status: "rejected"`, gửi sau
   đó bị 409:

```json
{"reviewer": "pm-alpha", "reason": "Thiếu số liệu rủi ro"}
```

## Kiểm chứng

Cửa sổ 3 riêng trong `w6-starter` (không tắt cửa sổ API 8000):

```powershell
..\.venv\Scripts\Activate.ps1
python -m pytest -q
python scripts/run_workflow_eval.py
python scripts/evaluate_workflow.py
```

- `pytest`: unit test bản giả, không cần OpenAI/mock Jira thật.
- `run_workflow_eval.py`: 10 workflow case tự thiết kế (kit không có
  gold Tuần 6; case 8-10 là 3 lỗi gài: Jira tắt, tài liệu thiếu, LLM
  lỗi), dùng bản giả nên không tốn API, ghi
  `reports/w6_workflow_results.json`.
- `evaluate_workflow.py`: chấm mốc ≥9/10, 100% send gated by
  approval, 3/3 lỗi gài an toàn.

Giới hạn nói thẳng: 10 case tự thiết kế và eval dùng bản giả; phần
bằng chứng thật kiểm bằng demo giao diện với mock Jira thật, kho
RAG pgvector và
model thật. Lượt đo bằng key luyện tập cho tới khi AI Lead cấp key
chính thức.
