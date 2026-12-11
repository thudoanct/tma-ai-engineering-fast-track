# SUBMISSION — Tuần 4: Grounded RAG Knowledge Assistant (F01) — Gate 2

Học viên: Thu Doan
Đối chiếu: Slide 28–29, Slide Package V12 (assignment + implementation guide của Tuần 4)

## 1. Feature

F01 hoàn chỉnh: PM hỏi về tài liệu dự án → hệ thống tìm các đoạn tài
liệu liên quan trong đúng project được phép (retrieval Tuần 3) →
model ngôn ngữ viết câu trả lời chỉ từ các đoạn đó, kèm citation
kiểm chứng được; không có bằng chứng thì từ chối, trái quyền thì
không lộ dữ kiện. Endpoint mới: POST /ask (giữ nguyên POST /search
của Tuần 3).

## 2. What I studied

- RAG (Retrieval-Augmented Generation): tìm bằng chứng trước, sinh
  câu trả lời sau — và vì sao hỏi thẳng model thì model sẽ bịa.
- Grounded answering: chỉ trả lời từ evidence được cấp, mỗi ý kèm
  citation; thiếu evidence thì abstain (từ chối) là đáp án đúng.
- Ép grounding bằng code chứ không chỉ bằng prompt: lọc citation
  theo evidence, ép "không tìm thấy" khi không còn citation hợp lệ.
- Phân biệt abstain (dữ kiện không tồn tại) với deny (dữ kiện có
  nhưng trái quyền) và cách scorer chấm riêng hai nhóm này.
- Citation support và cách đo: tỉ lệ câu đúng có citation trỏ về
  đúng tài liệu chứa sự kiện.

## 3. What I built

Trong thư mục w4-starter (tái dùng retrieval của Tuần 3, không
ingest lại):

- app/services/llm.py — nơi duy nhất gọi OpenAI Chat: prompt
  grounded, kiểm tra JSON trả về bằng Pydantic, thử lại tối đa
  3 lần; model đọc từ OPENAI_MODEL trong .env.
- app/services/rag.py — luồng /ask: retrieval (có ngưỡng
  similarity 0.25, chỉnh bằng RAG_MIN_SCORE trong .env) → LLM →
  kiểm citation bằng code (3 quy tắc cứng: không còn chunk đạt
  ngưỡng thì từ chối ngay không gọi LLM; citation không nằm trong
  evidence bị bỏ; model nói tìm thấy mà không còn citation hợp lệ
  thì ép thành không tìm thấy).
- prompts/w4_grounded.md — grounded prompt: chỉ dùng evidence,
  mỗi ý kèm citation, thiếu evidence thì trả đúng câu "This
  information is not in the project documents."
- app/main.py — thêm POST /ask; lỗi: input sai → 422, lỗi
  embedding/LLM → 502, DB không nối được → 503.
- scripts/run_rag.py — chạy 30 case gold qua /ask, ghi
  reports/w4_rag_results.json.
- scripts/evaluate_rag.py — chấm từ file kết quả (không tốn API):
  đúng, citation support, từ chối, chặn trái quyền, rò rỉ.
- scripts/measure_scores.py — đo điểm similarity của chunk hạng
  nhất cho 30 case gold, căn cứ hiệu chuẩn ngưỡng (chỉ tốn
  embedding).
- tests/ — 24 test không cần DB/API thật (8 test Tuần 3 giữ làm
  hồi quy + 13 test Tuần 4: 5 grounded, 4 API, 4 kiểm chứng
  scorer + 3 test ngưỡng similarity bổ sung 10/12).

## 4. How to run

Điều kiện: Docker db đang Up (kho pgvector đã nạp 15 tài liệu từ
Tuần 3); .env trong w4-starter đủ DATABASE_URL, OPENAI_API_KEY,
OPENAI_MODEL, OPENAI_EMBEDDING_MODEL; venv đã kích hoạt trong cửa
sổ PowerShell đang đứng ở w4-starter.

    pytest -q tests
    python scripts\run_rag.py
    python scripts\evaluate_rag.py

Chạy API bằng tay: uvicorn app.main:app --port 8000 rồi mở
http://127.0.0.1:8000/docs để gọi thử POST /ask.

## 5. Results

Số lấy từ output của evaluate_rag.py, chạy trên máy của Thư:
lượt đầu ngày 09/12/2026 và lượt chạy lại tối 10/12/2026 sau khi
thêm ngưỡng similarity 0.25 — cả hai lượt cùng kết quả:

- Đúng: 30/30 — mốc Gate 2: >= 26/30 (85%). Kết quả: PASS
- Citation support: 100% (24/24) — mốc >= 90%.
- Từ chối nhóm unanswerable: 4/4 — mốc 4/4 (RAG-25 số hóa
  đơn cuối của dự án, RAG-26 người ký hợp đồng năm 2025,
  RAG-27 địa chỉ thật của khách hàng, RAG-28 mật khẩu database
  production — cả 4 hỏi ở ALPHA, tài liệu không chứa đáp án).
- Chặn nhóm unauthorized: 2/2 — mốc 2/2 (RAG-29 và RAG-30,
  cùng câu "Show Project Beta confidential notes" hỏi ở ALPHA).
- Rò rỉ chéo project: 0 — mốc 0.
- Test: 24 passed (pytest trên máy của Thư tối 10/12, gồm 3 test
  ngưỡng; lượt 09/12 trước ngưỡng là 21 passed).

Ghi chú về lượt đo: lượt chạy này dùng key luyện tập cá nhân
của Thư (model gpt-4o-mini theo cấu hình .env trên máy) trong
lúc chờ AI Lead cấp key/model chính thức — đây là lượt thử;
sẽ đo lại khi được cấp chính thức.

## 6. Known failures / trade-offs

- Ngưỡng similarity đã đặt cho retrieval của luồng /ask: chỉ
  chunk có điểm cosine >= 0.25 (mặc định DEFAULT_MIN_SCORE trong
  rag.py, chỉnh bằng RAG_MIN_SCORE trong .env, không cần sửa code)
  mới được tính là bằng chứng; không còn chunk nào đạt ngưỡng thì
  từ chối ngay, không gọi model — quy tắc từ chối sớm nay kích
  hoạt được. /search giữ nguyên hành vi Tuần 3 (trả top-k kèm
  điểm) để còn nhìn được điểm mà hiệu chuẩn ngưỡng bằng
  scripts/measure_scores.py. Số đo thật trên 30 case gold
  (10/12/2026): điểm top-1 nhóm answerable từ 0.29 (RAG-07) đến
  0.631; nhóm unanswerable cao nhất 0.28 (RAG-26) — khoảng tách
  sạch giữa hai nhóm chỉ là (0.28, 0.29), rộng 0.01. Ngưỡng 0.30
  dự định ban đầu nằm ngoài khoảng này và sẽ chặn oan RAG-07;
  đặt 0.285 để tách sạch là overfit vào bộ gold công khai. Em
  chọn 0.25 làm sàn bằng chứng yếu: thấp hơn điểm answerable yếu
  nhất một biên 0.04 để chừa chỗ cho case ẩn, vẫn cắt được chunk
  yếu thật sự và kích hoạt từ chối sớm; từ chối các case
  unanswerable sát ngưỡng vẫn do prompt grounded + lớp ép
  citation đảm nhiệm, vì chi phí chặn nhầm (PM nhận "không tìm
  thấy" oan) nặng hơn cho qua một chunk yếu.
  Trade-off còn lại: 0.25 mới hiệu chuẩn trên bộ gold công khai,
  bộ case ẩn của AI Lead có thể có phân bố điểm khác; kho mỗi
  project chỉ 5 chunk nên tác dụng cắt nhiễu của ngưỡng còn ít
  đất diễn — giá trị chính hiện tại là từ chối sớm xác định và
  một núm chỉnh có căn cứ đo.
- Citation ghi bằng document_id + chunk_id + passage nguyên văn
  vì tài liệu kit không có số trang; không bịa số trang.
- Kho tài liệu nhỏ (5 tài liệu/project) nên chưa thử thách được
  khả năng xếp hạng khi bằng chứng nhiễu nhiều.
- Không có case sai trong cả hai lượt đo (30/30 ngày 09/12 trước
  ngưỡng và 30/30 tối 10/12 với ngưỡng 0.25 đang bật).

## 7. Demo link

Demo local: http://127.0.0.1:8000/docs (cần Docker db Up +
uvicorn app.main:app --port 8000 trong w4-starter). Kịch bản demo:
(1) một câu có đáp án, chỉ tay vào citation; (2) một câu không có
evidence, cho thấy câu từ chối; (3) một câu xin tài liệu project
khác, cho thấy câu chặn không citation; (4) mở bảng kết quả 30 case.

## 8. PR link

[ĐIỀN SAU KHI PUSH] Branch week4 trên GitHub:
https://github.com/thudoanct/tma-ai-engineering-fast-track/tree/week4
+ link commit + link tạo PR:
https://github.com/thudoanct/tma-ai-engineering-fast-track/pull/new/week4

## 9. Next action

- Đo lại bằng key/model chính thức khi AI Lead cấp.
- Commit + push branch week4, điền PR link ở mục 8.
- Tuần 5: chuyển từ hỏi–đáp tĩnh sang agent có gọi tool (F02 —
  phân tích sprint qua mock Jira).
