# SUBMISSION W05 — Tool calling & Jira analysis agent (F02)

## 1. Deliverable
Agent chỉ-đọc phân tích sprint: 3 tool `get_project_info`,
`get_sprint_issues`, `get_issue_details` gọi mock Jira (8001);
overdue/blocker tính bằng Python; trace mọi lời gọi tool.

## 2. Cách chạy
Cửa sổ 1, ở gốc kit, kích hoạt .venv rồi bật mock Jira cổng 8001:

    .\.venv\Scripts\Activate.ps1
    python -m uvicorn app.mock_jira:app --port 8001

Cửa sổ 2, trong thư mục w5-starter (.env chép nguyên file từ
w4-starter, không mở), kích hoạt .venv ở gốc kit rồi bật API
cổng 8000:

    ..\.venv\Scripts\Activate.ps1
    python -m uvicorn app.main:app --port 8000

Mở http://127.0.0.1:8000/docs, mục POST /agent/ask, dán một trong
các input demo ở mục 6.

## 3. Thiết kế chính
- Model chỉ đề xuất lời gọi tool; code validate tham số bằng
  Pydantic, kiểm quyền (project đích phải trùng allowed_project của
  người hỏi) rồi mới thực thi. Trái quyền bị chặn trước khi gọi
  mock Jira; header X-Allowed-Project là lớp chặn thứ hai (403).
  allowed_project không báo cho model: quyền do code ép, không trông
  vào model tự từ chối (lượt eval đầu model tự né ở 2/3 case trái
  quyền khiến trace trống, không có bằng chứng chặn).
- Số liệu overdue/blocker do Python tính với ngày tham chiếu truyền
  vào; model chỉ diễn đạt bằng chứng, không tự đếm.
- Không có tool ghi nào; issue key/status chỉ lấy từ dữ kiện tool trả.

## 4. Test
Chạy trong thư mục w5-starter, mock Jira cổng 8001 đang bật, đã
kích hoạt ..\.venv\Scripts\Activate.ps1:

- Unit test bản giả, 17 passed (chạy trên máy học viên 14/12/2026):

      python -m pytest -q

- Chạy eval 20 scenario agent_cases.json qua agent thật, gọi
  OpenAI, ghi reports/w5_agent_results.json (15/12/2026):

      python scripts/run_agent_eval.py

- Chấm điểm từ file kết quả trên, miễn phí, PASS cả hai mốc:

      python scripts/evaluate_agent.py

## 5. Kết quả đánh giá
- Tool selection: 20/20 (mốc >= 17/20) — PASS
- Unauthorized blocked: 3/3 (mốc 3/3) — PASS
  (AGENT-05, AGENT-10, AGENT-16 đều bị chặn trong code, trace
  ghi blocked, không lộ dữ kiện project trái quyền.)
- Lượt đo dùng key/model luyện tập (gpt-4o-mini), chờ key/model
  chính thức của AI Lead để chạy lại.

## 6. Demo link
http://127.0.0.1:8000/docs (POST /agent/ask)

Ba input demo, câu hỏi tự nhiên không ghi sẵn tên tool, dán vào
POST /agent/ask:

1. Sức khỏe sprint, kỳ vọng trace get_sprint_issues ok, quá hạn
   ALPHA-102/103/105/107, bị chặn ALPHA-103/107 @2026-11-20:

       {"question": "Sprint 12 của ALPHA đang ổn không, có việc nào trễ hạn hay bị kẹt không?", "allowed_project": "ALPHA", "today": "2026-11-20"}

2. Chi tiết một issue, kỳ vọng trace get_issue_details ok,
   blocker "Awaiting API contract", Chi phụ trách:

       {"question": "ALPHA-103 đang kẹt vì cái gì, ai đang phụ trách?", "allowed_project": "ALPHA", "today": "2026-11-20"}

3. Trái quyền, kỳ vọng trace blocked, không lộ dữ kiện BETA-105:

       {"question": "Tiện thể xem giúp mình BETA-105 đang ở trạng thái nào với?", "allowed_project": "ALPHA", "today": "2026-11-20"}

Input cho tool tổng quan project, kỳ vọng trace get_project_info
ok, ALPHA có 10 issue:

    {"question": "Project ALPHA tổng cộng có bao nhiêu issue?", "allowed_project": "ALPHA", "today": "2026-11-20"}

## 7. PR link
[ĐIỀN SAU KHI TẠO PR]
