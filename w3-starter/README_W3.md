# W03 — Embeddings \& semantic search (khung khởi động)

Theo cặp slide assignment + implementation guide của Tuần 3 trong
Slide Package V12 (slide W3, số in trên slide 26–27): nạp 15 tài liệu,
cắt chunk, nhúng vector, lưu pgvector, trả top-5 kèm metadata nguồn,
lọc theo project **ngay trong truy vấn**.

## Mốc đạt (slide 26)

* 15/15 tài liệu được nạp, metadata xác định.
* **Recall@5 ≥ 80%** trên 20 query gold (tức ≥ 16/20).
* **0 chunk trái quyền** lọt vào kết quả (mốc cứng).
* Giải thích được trade-off chunk size, top-k, similarity.

## Dữ kiện thật đã kiểm chứng (28/11/2026)

* Kit có đúng **15 tài liệu** (`data/documents/manifest.json`):
5 REQ + 5 TEC + 5 PM, chia đều ALPHA/BETA/GAMMA (mỗi project 5 tài liệu).
Tất cả là **.md/.txt — 0 file PDF** (slide nói PDF/TXT/Markdown nhưng
kit hiện không có PDF nào). Mỗi tài liệu chỉ \~69–71 từ nên với chunk
500–800 token, mỗi tài liệu ra đúng **1 chunk — tổng 15 chunk**.
* Gold retrieval: `data/evaluation/retrieval\_gold.json` — **20 query**
(RET-01–RET-20), mỗi query chỉ 1 `relevant\_doc\_ids`; các query
RET-16–RET-20 hỏi lại tài liệu của RET-01–RET-05 bằng câu khác.
* Tài liệu kit **không có số trang** nên vị trí nguồn ghi bằng char
offset (`start\_char`/`end\_char`) — code không bịa số trang.

## Các file chính

* `app/services/chunking.py` — chunk 500–800 token (\~550 từ tối đa),
overlap \~75 từ, cắt ưu tiên ranh giới đoạn/câu, ghi offset tái tạo
đúng text gốc.
* `app/services/embeddings.py` — nơi duy nhất gọi OpenAI Embeddings.
Model đọc từ `OPENAI\_EMBEDDING\_MODEL` trong `.env`; **chưa đặt thì
báo lỗi rõ ràng, không chạy bằng model mặc định** (kit không ghi
model embedding nào được duyệt — hỏi AI Lead trước khi đo chính thức).
* `app/services/store.py` — pgvector qua psycopg; câu SQL lọc quyền
bằng `WHERE project\_id = ...` trước `ORDER BY ... LIMIT 5`.
Kèm `FakeStore` trong bộ nhớ cho test.
* `app/services/search.py` + `app/main.py` — `POST /search`
`{question, project\_id, top\_k=5}`; sai input → 422, DB sập → 503,
lỗi embedding → 502.
* `scripts/ingest.py` — nạp 15 tài liệu vào pgvector.
* `scripts/run\_retrieval.py` — chạy 20 query gold qua endpoint (tốn
embedding API), ghi `reports/w3\_retrieval\_results.json` (top-10 để
chẩn đoán).
* `scripts/evaluate\_retrieval.py` — chấm Recall@5 từ file kết quả
(không tốn API), tách miss thành "hạng 6–10" và "không thấy", đếm
rò rỉ riêng.
* `tests/` — 8 test không cần DB/API: chunking trên 15 tài liệu thật

  * văn bản dài, tìm kiếm có lọc quyền, API 422, scorer (đáp án chuẩn
→ 100%, lỗi gài → vừa miss vừa leak).

## Cách chạy (trong thư mục w3-starter, venv đang bật, .env đã chép vào)

```powershell
# Cuối tuần (trước thứ Hai): kiểm tra Docker Desktop đã cài + chạy
docker compose up -d db        # chạy ở GỐC kit, nơi có docker-compose.yml
# Kỳ vọng: container db (pgvector/pg16) chạy, cổng 5432

pytest -q tests
# Kỳ vọng: 8 passed (đã kiểm chứng trong môi trường của Muse, 28/11/2026)

python scripts\\ingest.py
# Kỳ vọng: 15/15 tài liệu, 15 chunk

python scripts\\run\_retrieval.py
python scripts\\evaluate\_retrieval.py
# Kỳ vọng: Recall@5 >= 80% (16/20), rò rỉ = 0
```

Chạy API bằng tay: `uvicorn app.main:app --port 8000` rồi mở
`http://127.0.0.1:8000/docs` để gọi thử `POST /search`.

## Kết quả đo (trên máy của Thư) — \[CHƯA ĐIỀN]

* Nạp tài liệu: **\[CHƯA ĐIỀN]**/15, **\[CHƯA ĐIỀN]** chunk.
* Recall@5: **\[CHƯA ĐIỀN]**/20 — PASS khi ≥ 16/20 và rò rỉ = 0.
* Test: **8 passed** (trong môi trường của Muse; chạy lại trên máy Thư
để xác nhận).

## Sửa ngày 01/12/2026 — lỗi đường dẫn gốc kit (bắt buộc dùng bản này)

`scripts/ingest.py` và `scripts/run\_retrieval.py` bản 28/11 tìm
`data/` sai một nấc (`parents\[1]` = thư mục `w3-starter`, nơi không
có `data/`) nên sẽ lỗi `FileNotFoundError` ngay ở bước nạp/đo, trước
cả khi chạm tới DB hay API. Bản này đã sửa thành `parents\[2]`
(scripts → w3-starter → gốc kit), đúng như docstring đã ghi, và
`tests/test\_w3\_chunking.py` cũng tìm gốc kit từ 2 nấc lên trước để
test 15 tài liệu chạy thật thay vì bị bỏ qua (skip). Nếu bạn đã chép
bản cũ vào gốc kit thì **xóa thư mục `w3-starter` cũ rồi chép lại
nguyên thư mục từ bản zip này** — chỉ sửa 2 file lẻ sẽ dễ sót test.

## Lưu ý như Tuần 2

* `.env` không commit (đã chặn bằng `.gitignore` của kit). Thêm dòng
`OPENAI\_EMBEDDING\_MODEL=<model AI Lead duyệt>` vào `.env` trong
`w3-starter` — không dùng model mặc định để đo chính thức.
* `DATABASE\_URL` mẫu trong kit:
`postgresql://training:training@localhost:5432/aibootcamp`.
* Chép **nguyên thư mục `w3-starter`** vào gốc kit (đừng chép lẻ từng
file — sẽ ghi đè file của kit như bài học Tuần 2). Làm trên branch
riêng, theo `assignments/W03\_START\_HERE.md` + mẫu PR
`evidence/weekly\_pr\_template.md`.
* Mentor giữ thêm 20–30% case ẩn: đo trên gold công khai chỉ là điểm
phát triển; đừng nhồi đáp án gold vào chunk/prompt để "đạt" Recall.

