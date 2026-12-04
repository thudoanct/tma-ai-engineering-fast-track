# W03 Submission — Embeddings & Semantic Search

## 1. Feature

Document Search Service: nạp 15 tài liệu dự án vào pgvector và cung cấp
`POST /search` — tìm top-5 đoạn liên quan nhất theo ý nghĩa (semantic
search), kèm metadata nguồn, chỉ trong phạm vi project được phép.

## 2. What I studied

- Slide 26–27 (W3 assignment + implementation guide), Slide Package V12.
- Embedding & vector similarity: biến đoạn văn thành vector số; đo độ
  gần ý nghĩa bằng cosine similarity.
- Chunking: cắt tài liệu 500–800 token, overlap ~75 từ, cắt ưu tiên
  ranh giới đoạn/câu, ghi vị trí nguồn bằng char offset.
- pgvector: lưu vector trong PostgreSQL, lọc quyền bằng
  `WHERE project_id = ...` ngay trong truy vấn trước `ORDER BY ... LIMIT 5`.
- Đánh giá retrieval bằng Recall@5 trên bộ gold 20 query.
- OpenAI Embeddings Guide, OpenAI Retrieval Guide,
  DeepLearning.AI — Vector Databases.

## 3. What I built

- `app/services/chunking.py` — cắt chunk 500–800 token, overlap ~75 từ,
  offset tái tạo đúng text gốc.
- `app/services/embeddings.py` — nơi duy nhất gọi OpenAI Embeddings;
  model đọc từ `OPENAI_EMBEDDING_MODEL` trong `.env`, chưa đặt thì báo
  lỗi rõ ràng (không chạy model mặc định).
- `app/services/store.py` — pgvector qua psycopg; SQL lọc project
  trước khi xếp hạng và lấy top-5.
- `app/services/search.py` + `app/main.py` — `POST /search`
  `{question, project_id, top_k=5}`; input sai → 422, DB sập → 503,
  lỗi embedding → 502.
- `scripts/ingest.py` — nạp 15 tài liệu vào pgvector.
- `scripts/run_retrieval.py` — chạy 20 query gold qua endpoint, ghi
  `reports/w3_retrieval_results.json`.
- `scripts/evaluate_retrieval.py` — chấm Recall@5 từ file kết quả,
  tách miss thành "hạng 6–10" và "không thấy", đếm rò rỉ riêng.
- `tests/` — 8 test tự viết (chunking trên tài liệu thật, tìm kiếm có
  lọc quyền, API 422, kiểm chứng scorer).

## 4. How to run

```powershell
# Ở gốc kit:
docker compose up -d db

# Trong w3-starter (venv đã bật, .env đã chép vào):
pytest -q tests
python scripts\ingest.py
python scripts\run_retrieval.py
python scripts\evaluate_retrieval.py

# Chạy API thủ công:
uvicorn app.main:app --port 8000   # mở http://127.0.0.1:8000/docs
```

## 5. Results

- Nạp tài liệu: **15/15** tài liệu, **15** chunk (chạy thật trên máy
  của em, tối 01/12/2026).
- Đo retrieval: đủ **20/20** query RET-01→RET-20, đã ghi
  `reports/w3_retrieval_results.json` (tối 01/12/2026).
- Recall@5: **20/20 = 100%** (mốc đạt ≥ 16/20) — **PASS** (chấm bằng
  `scripts/evaluate_retrieval.py`, sáng 02/12/2026). Cả 20 query đều
  HIT: tài liệu đúng ở hạng 1 ×5 (RET-02, RET-06, RET-07, RET-11,
  RET-17), hạng 2 ×2, hạng 3 ×6, hạng 4 ×4, hạng 5 ×3; miss ở hạng 6–10: 0; không thấy trong top-10: 0.
- Rò rỉ trái quyền (chunk của project khác lọt vào top-5): **0**
  (mốc cứng = 0).
- Unit test: **8 passed** trên máy của em, ngày 01/12/2026
  (1 warning, 0,75s).
- Kiểm tra bằng mắt qua /docs: chưa thực hiện riêng; kết quả máy
  chấm cho RET-01 ("What is the UAT sign-off date for Project
  Alpha?") là HIT, tài liệu đúng REQ-01 ở hạng 3.

## 6. Known failures / trade-offs

- Query chưa đạt: không có — 20/20 query đều HIT trong top-5.
- Lỗi đã gặp và đã sửa khi chạy thật: bản đầu của starter chưa nạp
  file `.env` (thiếu bước `load_dotenv()`) nên cả 20 query trả 503
  "Chưa đặt DATABASE_URL trong .env"; test dùng bản giả nên không
  phát hiện, chỉ chạy thật mới lộ. Đã vá `app/main.py` +
  `scripts/ingest.py` để nạp `.env` ở gốc w3-starter, chạy lại đạt.
- Ingest có lúc khựng vài phút ở một tài liệu do API embedding
  treo và tự thử lại; chạy lại ingest an toàn vì ghi theo kiểu
  ghi đè (upsert), không nhân đôi chunk.
- Trade-off chunk size: chunk nhỏ định vị chính xác nhưng dễ mất ngữ
  cảnh; chunk lớn giữ ngữ cảnh nhưng loãng chủ đề trong một vector.
  Chọn 500–800 token + overlap vừa phải làm điểm cân bằng khởi điểm.
- Tài liệu trong kit rất ngắn (~70 từ/tài liệu) nên mỗi tài liệu ra
  đúng 1 chunk — tham số chunking chưa được thử thách trên tài liệu dài.
- Tài liệu kit không có số trang nên vị trí nguồn ghi bằng char
  offset thay vì số trang (không bịa số trang).
- Lượt đo này dùng key luyện tập cá nhân và model
  text-embedding-3-small (1.536 chiều) trong lúc chờ AI Lead duyệt
  model/key chính thức; sẽ đo lại khi được cấp.

## 7. Demo link

Demo chạy local trên máy học viên (không có bản public):
http://127.0.0.1:8000/docs — trang thử trực tiếp endpoint
POST /search. Cách chạy: bật container db (`docker compose up -d db`
ở gốc kit), rồi trong thư mục w3-starter chạy
`uvicorn app.main:app --port 8000`.

## 8. PR link

Branch nộp bài: https://github.com/thudoanct/tma-ai-engineering-fast-track/tree/week3
(commit 45af1de trên main:
https://github.com/thudoanct/tma-ai-engineering-fast-track/commit/45af1de).
Tạo PR từ branch week3:
https://github.com/thudoanct/tma-ai-engineering-fast-track/pull/new/week3

## 9. Next action

- Tuần 4: RAG — dùng các chunk đã nạp để trả lời kèm trích dẫn nguồn.
- Đo lại bằng key/model chính thức khi AI Lead cấp.
