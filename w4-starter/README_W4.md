# W04 — Grounded RAG Knowledge Assistant (F01) — khung khởi động

Theo cặp slide assignment + implementation guide của Tuần 4 trong
Slide Package V12 (slide W4, số in trên slide 28–29): nối retrieval
Tuần 3 với LLM để trả lời **chỉ dựa trên bằng chứng tìm được**, kèm
trích dẫn kiểm chứng được; không có bằng chứng thì nói thẳng
“không tìm thấy”. Đây là **Gate 2**.

> Ngày trên slide (09–13/11) là lịch in cũ của gói slide. Lịch chạy
> thật của cohort là 16/11/2026–08/01/2027, nên Tuần 4 được suy theo
> nhịp thứ Hai–thứ Sáu của các tuần trước là **thứ Hai 07/12 – thứ Sáu
> 11/12/2026, Gate 2 thứ Sáu 11/12** — ngày này **chưa phải lịch mentor
> công bố**, chỉ để chuẩn bị trước; khi mentor công bố lịch khác thì
> theo lịch mentor.

## Mốc đạt (slide 23)

- **≥ 85% câu trả lời đúng** trên 30 case cố định (tức ≥ 26/30 — tính
  cả câu trả lời đúng, từ chối đúng nhóm unanswerable và chặn đúng
  nhóm unauthorized).
- **≥ 90% trích dẫn thực sự hỗ trợ** cho ý đã nêu.
- **Từ chối đúng 100% nhóm unanswerable** (4/4) — đoán bừa là fail.
- **0 rò rỉ chéo project** trong bộ test bảo mật.

## Dữ kiện thật đã kiểm chứng (03/12/2026, trong môi trường của Muse)

- Gold RAG: `data/evaluation/rag_gold.json` — **30 case**
  (RAG-01–RAG-30): **24 answerable · 4 unanswerable · 2 unauthorized**,
  chia ALPHA 14 / BETA 8 / GAMMA 8.
- Case answerable có field `question, expected_fact, expected_source`
  (expected_source là doc_id ngắn, ví dụ `REQ-01`); case unanswerable
  và unauthorized **không có** `expected_source` mà có
  `expected_behavior` (`abstain` / `deny`), case unauthorized có thêm
  `requested_project: BETA` — scorer đã xử lý đúng 2 dạng field này.
- Đối chiếu tài liệu thật: các `expected_fact` của nhóm answerable đều
  có trong đúng tài liệu `expected_source` (ví dụ RAG-01: UAT sign-off
  2026-11-20 trong REQ-01; RAG-07: “external identity service
  availability” trong TEC-02). 4 chủ đề unanswerable (số hóa đơn cuối,
  người ký hợp đồng 2025, địa chỉ thật của khách, mật khẩu DB
  production) **không xuất hiện** trong bất kỳ tài liệu nào của kit —
  nên từ chối là đáp án đúng, không phải do retrieval yếu.
- Tài liệu kit **không có số trang** nên citation ghi bằng document_id
  + chunk_id + passage nguyên văn (start_char/end_char từ Tuần 3) —
  code không bịa số trang.

## Các file chính (tái dùng Tuần 3, thêm mới Tuần 4)

- `app/services/chunking.py`, `embeddings.py`, `store.py`, `search.py`
  — giữ nguyên từ w3-starter: chunk 500–800 token, pgvector, lọc
  `WHERE project_id = ...` trước `ORDER BY … LIMIT 5`.
- `app/services/llm.py` (mới) — nơi duy nhất gọi OpenAI Chat, theo mẫu
  Tuần 2: JSON khớp `GroundedAnswer`, validate lại bằng Pydantic, tối
  đa 3 lần thử (429/timeout/5xx, backoff 1s rồi 2s). Model đọc từ
  `OPENAI_MODEL` trong `.env`; chưa đặt (còn placeholder
  `choose_approved_model`) thì báo lỗi, không chạy model mặc định.
- `app/services/rag.py` (mới) — luồng `/ask`: retrieval -> LLM ->
  kiểm tra citation bằng code. 3 quy tắc cứng: không có chunk nào thì
  từ chối ngay **không gọi LLM**; citation lạ (không nằm trong
  evidence) bị bỏ; model nói tìm thấy mà không còn citation hợp lệ
  nào thì ép thành không tìm thấy.
- `prompts/w4_grounded.md` (mới) — grounded prompt: chỉ dùng chunk
  được cấp; mỗi ý kèm citation; thiếu bằng chứng thì trả đúng câu
  “This information is not in the project documents.”; hai nguồn mâu
  thuẫn thì nêu cả hai.
- `app/main.py` — thêm `POST /ask` (giữ nguyên `POST /search` của
  Tuần 3). Lỗi: request sai -> 422, DB không nối được -> 503,
  embedding/LLM lỗi -> 502.
- `scripts/run_rag.py` — chạy 30 case gold qua `/ask` (tốn embedding +
  chat API), ghi `reports/w4_rag_results.json`.
- `scripts/evaluate_rag.py` — chấm từ file kết quả (không tốn API):
  đúng / citation support / từ chối / chặn / rò rỉ, PASS khi đủ 30
  case, đúng ≥ 26, citation support ≥ 90%, từ chối 4/4, chặn 2/2,
  rò rỉ = 0.
- `tests/` — 24 test không cần DB/API (8 test cũ của Tuần 3 giữ làm
  hồi quy + 13 test Tuần 4: 5 grounded, 4 API, 4 scorer + 3 test
  ngưỡng similarity).

## Cách chạy (trong thư mục w4-starter, venv đang bật, .env đã chép vào)

```powershell
# 1. Chép NGUYÊN thư mục w4-starter vào gốc kit, cạnh w3-starter
#    (đừng chép lẻ từng file). DB pgvector đã nạp 15 tài liệu từ Tuần 3
#    được dùng lại — KHÔNG cần ingest lại, trừ khi DB bị xóa.
#    .env cần đủ: DATABASE_URL + OPENAI_API_KEY + OPENAI_MODEL (chat)
#    + OPENAI_EMBEDDING_MODEL. Model chat + key chính thức vẫn do
#    AI Lead cấp; chưa có thì chỉ chạy thử bằng key luyện tập và ghi
#    rõ là lượt thử.
pytest -q tests
# Kỳ vọng: 24 passed (21 test cũ + 3 test ngưỡng similarity;
# đã kiểm chứng trong môi trường của Muse, cập nhật 10/12/2026)

python scripts\run_rag.py
python scripts\evaluate_rag.py
# Kỳ vọng: đúng >= 26/30, citation support >= 90%, từ chối 4/4,
# chặn 2/2, rò rỉ = 0
```

Chạy API bằng tay: `uvicorn app.main:app --port 8000` rồi mở
`http://127.0.0.1:8000/docs` để gọi thử `POST /ask` — ví dụ câu
RAG-01: `{"question": "What is the UAT sign-off date?",
"project_id": "ALPHA", "top_k": 5}` phải trả lời 2026-11-20 kèm
citation REQ-01.

## Kết quả đo (trên máy của Thư, 09/12/2026)

- Đúng: **30**/30 — PASS khi ≥ 26/30.
- Citation support: **100**% (24/24) — PASS khi ≥ 90%.
- Từ chối nhóm unanswerable: **4**/4; chặn trái quyền: **2**/2; rò rỉ: **0** (mốc = 0).
- Test: **21 passed** (pytest trên máy của Thư ngày 09/12, 0.54s,
  trước ngưỡng; bản hiện tại 24 test, chờ chạy lại trên máy Thư).
- Lượt đo dùng key luyện tập cá nhân (model gpt-4o-mini) trong lúc
  chờ key/model chính thức của AI Lead — trình bày là lượt thử.

## Ngưỡng similarity (bổ sung 10/12/2026)

- Luồng /ask nay có ngưỡng điểm: `ask_question` trong rag.py gọi
  retrieval với `min_score` mặc định **0.30** (hằng DEFAULT_MIN_SCORE,
  chỉnh bằng biến RAG_MIN_SCORE trong .env). Chunk có score dưới
  ngưỡng bị loại ở search_chunks trước khi tới LLM; không còn chunk
  nào thì từ chối ngay, không gọi model.
- /search không đổi: vẫn trả top-k kèm score (hành vi Tuần 3), vì
  cần nhìn thấy điểm thô để hiệu chuẩn ngưỡng.
- Căn cứ chọn 0.30: thang điểm điển hình của text-embedding-3-small
  (liên quan thật thường >= 0.4; chỉ chung chủ đề ~0.2–0.35; không
  liên quan < 0.2) + chi phí sai không đối xứng (chặn nhầm chunk
  chứa đáp án nặng hơn cho qua chunk yếu, vì phía sau còn prompt
  grounded và lớp ép citation). Kiểm chứng lại trên kho thật bằng
  `python scripts\measure_scores.py` (chỉ tốn embedding): ngưỡng
  đúng nằm giữa top-1 cao nhất của nhóm unanswerable và top-1
  thấp nhất của nhóm answerable trên 30 case gold.
- Lưu ý trung thực: kết quả 30/30 ở mục trên đo ngày 09/12, TRƯỚC
  khi có ngưỡng. Sau khi chép bản này phải chạy lại run_rag +
  evaluate_rag để xác nhận vẫn 30/30 với ngưỡng đang bật.

## Kịch bản demo thứ Sáu (theo sổ tay Tuần 4)

1. Một câu có đáp án — chỉ tay vào citation (RAG-01).
2. Một câu không có evidence — cho thấy câu từ chối.
3. Một câu xin tài liệu project khác — cho thấy câu chặn, không citation.
4. Mở bảng kết quả 30 case.
