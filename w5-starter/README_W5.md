# Tuần 5 — Agent phân tích sprint (F02)

Agent chỉ-đọc trả lời câu hỏi của PM về sprint bằng 3 tool gọi mock
Jira: `get_project_info`, `get_sprint_issues`, `get_issue_details`.
Model chỉ **đề xuất** lời gọi tool; code validate tham số (Pydantic),
kiểm quyền project, thực thi, ghi trace. Overdue/blocker do Python
tính (`app/services/analysis.py`), model chỉ diễn đạt.

## Kiến trúc

- `app/main.py` — `POST /agent/ask` {question, allowed_project, today?}
- `app/schemas.py` — khuôn request/response + khuôn tham số 3 tool
- `app/services/agent.py` — vòng lặp model ↔ tool, tối đa 5 lượt, ghi trace
- `app/services/tools.py` — khai báo tool cho model + kiểm quyền + thực thi
- `app/services/jira_client.py` — gọi mock Jira cổng 8001, header `X-Allowed-Project`
- `app/services/analysis.py` — `find_overdue(issues, today)`, `find_blockers`
- `app/services/llm.py` — nơi duy nhất gọi OpenAI (tool calling, temperature 0, retry ≤3)
- `prompts/w5_agent.md` — luật cho model: không bịa issue key, bị chặn thì nói rõ

## Chạy

Cửa sổ 1 — mock Jira (ở gốc kit, để chạy nền):

    .\.venv\Scripts\Activate.ps1
    python -m uvicorn app.mock_jira:app --port 8001

Cửa sổ 2 — API agent (trong w5-starter, .env chép từ w4-starter):

    ..\.venv\Scripts\Activate.ps1
    python -m uvicorn app.main:app --port 8000

Thử tại http://127.0.0.1:8000/docs — POST /agent/ask:

    {"question": "Sprint 12 của ALPHA có issue nào quá hạn hoặc đang bị chặn không?",
     "allowed_project": "ALPHA", "today": "2026-11-20"}

Kỳ vọng: trace có `get_sprint_issues` status ok; câu trả lời nêu
overdue ALPHA-102/103/105/107 và blocker ALPHA-103/107 (tính đến
2026-11-20). Hỏi project BETA khi allowed_project=ALPHA thì trace
ghi `blocked` và agent nói rõ không có quyền.

## Kiểm chứng

    python -m pytest -q tests          # 17 test, bản giả, không tốn API
    python scripts\run_agent_eval.py   # 20 scenario qua agent thật (tốn API)
    python scripts\evaluate_agent.py   # chấm: chọn tool >=17/20, chặn trái quyền 3/3

Ngày tham chiếu overdue truyền vào từ request/script, không tự lấy
ngày hệ thống trong hàm tính — due_date muộn nhất của kit là
2026-12-02 nên lấy ngày thật sẽ quá hạn toàn bộ.
