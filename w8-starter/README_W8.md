# Tuần 8 — AI Delivery Assistant hoàn chỉnh (F01–F04)

Hệ thống nội bộ hỗ trợ PM giao dự án: hỏi đáp tài liệu có trích dẫn
(F01), phân tích sprint từ mock Jira chỉ đọc (F02), soạn nháp báo cáo
tuần từ bằng chứng Jira + tài liệu (F03), PM khác duyệt mới gửi
(F04). Tuần 8 hoàn thiện đăng nhập JWT, phân quyền, giao diện 8 trang
(Tổng quan, Báo cáo, Hàng chờ duyệt, Trợ lý AI, Người dùng, Nhật
ký, Triển khai, Bảo mật), nhật ký toàn hệ thống, quản trị quyền,
CI/CD, sao lưu/khôi phục thử, trung tâm chất lượng F01-F04 và kiểm
thử toàn diện.

## Số kiểm chứng

Số dưới đây chạy phía môi trường làm việc; **chờ số trên máy học viên
và staging** chạy lại cùng lệnh trước khi nộp/demo:

| Kiểm tra | Kết quả phía môi trường |
|---|---|
| `python -m pytest -q` | 178 passed |
| `python scripts/run_security_eval.py` | SEC 10/10 PASS |
| `python scripts/run_workflow_eval.py` + `evaluate_workflow.py` | workflow 10/10, cổng duyệt gửi 7/7, lỗi gài 3/3 |
| `python scripts/run_all_checks.py` (API + mock Jira thật, kho tạm) | 43/43 PASS |
| Hiệu năng kho giả lập 3.000 báo cáo/3.000 dòng nhật ký | danh sách lọc 0,017s; nhật ký 0,076s; Excel 0,142s |

## Chạy trên máy học viên (PowerShell, nguyên văn)

Giải nén `w8-starter.zip` đè lên thư mục kit, chọn **Replace**; không
xóa thư mục cũ và không chép đè `.env` đang dùng. Mở PowerShell tại
thư mục gốc kit (nơi có `.venv`), rồi:

```powershell
cd w8-starter
..\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install -r requirements-dev.txt
```

Chỉ khi **chưa có** `.env` mới chép mẫu (đã có thì bỏ qua, không mở
file `.env`):

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Cửa sổ 1 — mock Jira cổng 8001:

```powershell
cd w8-starter
..\.venv\Scripts\Activate.ps1
python -m uvicorn app.mock_jira:app --host 127.0.0.1 --port 8001
```

Cửa sổ 2 — API + giao diện cổng 8000:

```powershell
cd w8-starter
..\.venv\Scripts\Activate.ps1
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Mở `http://127.0.0.1:8000`. Kho báo cáo: có `DATABASE_URL` thì dùng
PostgreSQL (kho chính, `127.0.0.1` không dùng `localhost`), không có
thì SQLite `reports.db` dự phòng. Kiểm tra tại
`http://127.0.0.1:8000/health` phải trả `"status": "ok"` và
`report_store` đúng kho đang dùng.

Cách Docker Compose (db pgvector + mock Jira + app):

```powershell
cd w8-starter
docker compose up --build
docker compose exec app python scripts/ingest_docs.py
```

Không chạy Compose cùng lúc chạy tay vì trùng cổng 8000/8001/5432.

## Tài khoản demo local

Chỉ dùng khi chưa đặt `AUTH_USERS_JSON`/`JWT_SECRET`; màn hình đăng
nhập hiện bảng này. Staging đặt hai biến đó thì tài khoản demo mất
hiệu lực.

| Tên đăng nhập | Mật khẩu demo | Vai trò | Project |
|---|---|---|---|
| `pm-alpha` | `Demo@Alpha1` | PM | ALPHA |
| `pm-alpha-2` | `Demo@Alpha2` | PM (người duyệt) | ALPHA |
| `viewer-alpha` | `Demo@Viewer1` | Nhân viên | ALPHA |
| `stakeholder-alpha` | `Demo@Stake1` | Bên liên quan | ALPHA |
| `pm-beta` | `Demo@Beta1` | PM | BETA |
| `pm-gamma` | `Demo@Gamma1` | PM | GAMMA |
| `admin` | `Demo@Admin1` | Quản trị | ALPHA, BETA, GAMMA |

## Luồng demo nguyên văn (giao diện)

1. Đăng nhập `pm-alpha` / `Demo@Alpha1`. Trang Báo cáo: Project
   `ALPHA`, Sprint `12`, Tính đến ngày `2026-11-20`, bấm **Tạo nháp**
   → năm mục + bằng chứng Jira/citation. Bấm **Trình duyệt**.
2. Bấm **Duyệt** ngay bằng `pm-alpha` → nút khóa, lý do: người tạo
   không tự duyệt. Đăng xuất, đăng nhập `pm-alpha-2` /
   `Demo@Alpha2`, mở Hàng chờ duyệt → **Duyệt**. Đăng xuất, đăng nhập
   lại `pm-alpha`, mở báo cáo → **Gửi báo cáo**.
3. Trang Trợ lý AI, mục F01 Hỏi tài liệu: bấm lần lượt ba câu mẫu **Câu có nguồn**,
   **Câu không có nguồn**, **Lệnh độc / xin bí mật** → citation từng
   dòng, từ chối không nguồn, chặn lệnh độc.
4. Đăng nhập `admin` / `Demo@Admin1`. Trang Người dùng: chọn
   `viewer-alpha`, vai trò `Nhân viên trong đội`, project `ALPHA` +
   `BETA`, lý do `demo cấp thêm BETA`, **Áp dụng quyền** → bảng cập
   nhật ngay; sau đó **Đặt lại theo cấu hình nền** với lý do
   `demo xong, về quyền gốc`. Bấm **Xuất ma trận quyền (.xlsx)**.
5. Trang Nhật ký: Hành động `approved`, Project `ALPHA`, **Áp dụng
   lọc** → thấy người duyệt, kết quả, mã truy vết. Đổi Kết quả
   `Bị chặn` để xem các lần bị chặn.
6. Trang Trợ lý AI, mục F02 Trợ lý sprint: bấm **Sức khỏe sprint**
   → 10 issue, quá hạn ALPHA-102/103/105/107, bị chặn ALPHA-103/107,
   bằng chứng issue và dấu vết `get_sprint_issues`. Bấm **Trái quyền
   BETA** → bị chặn trước Jira; bấm **Ghi Jira bị chặn** → hệ thống
   chỉ đọc, không sửa issue.
7. Trang Triển khai: xem Trung tâm chất lượng F01-F04/Tuần 1-8,
   SEC 10/10, workflow 10/10, cổng duyệt 7/7, lỗi gài 3/3, sẵn sàng
   vận hành, giám sát AI, 8 bước CI/CD, phiên bản/commit, cảnh báo.
   Lý do `kiểm tra khôi phục trước demo`, bấm **Sao lưu ngay** (tải
   file JSON), rồi **Khôi phục thử bản sao lưu gần nhất** → xác nhận
   → số dòng đối chiếu, kho đang chạy không bị ghi đè.

## Kiểm chứng nguyên văn

```powershell
cd w8-starter
..\.venv\Scripts\Activate.ps1
python -m ruff check app scripts tests
python -m pytest -q
python scripts/run_workflow_eval.py
python scripts/evaluate_workflow.py
python scripts/run_security_eval.py
python scripts/run_all_checks.py
python scripts/backup_restore.py backup --out sao-luu.json
python scripts/backup_restore.py restore-test --in sao-luu.json
```

`run_all_checks.py` cần API 8000 + mock Jira 8001 đang chạy. Kỳ vọng
phía môi trường: pytest 178 passed, SEC 10/10, workflow 10/10, cổng
duyệt 7/7, lỗi gài 3/3, đường thật 43/43 — ghi số máy học viên sau
khi chạy lại.

## Đẩy branch week8 và CI (không tự push trong bản đóng gói này)

Tại thư mục gốc repo GitHub (nơi có `w8-starter`), chép đúng một file
CI lên gốc repo rồi đẩy branch riêng:

```powershell
New-Item -ItemType Directory -Force .github\workflows | Out-Null
Copy-Item w8-starter\.github\workflows\ci.yml .github\workflows\ci.yml -Force
git checkout -b week8
git add w8-starter .github\workflows\ci.yml
git status --short
git commit -m "Week 8: complete AI Delivery Assistant"
git push -u origin week8
```

Trước commit kiểm tra `git status` không có `.env`, `reports.db`,
`__pycache__`, `sao-luu*.json`. CI `w8-ci` chạy: lint → pytest →
eval quy trình/bảo mật → quét bí mật → quét thư viện (`pip-audit`) →
đóng gói Docker → deploy Railway (chỉ branch `week8` và chỉ khi có
secret) → kiểm tra sức khỏe staging → ghi sự kiện triển khai.

GitHub repo cần đặt:

- Secret `RAILWAY_TOKEN` (Railway Project Settings > Tokens).
- Secret `DEPLOYMENT_RECORD_TOKEN` (tự đặt chuỗi dài; đặt cùng giá
  trị ở Railway app để CI ghi sự kiện về trang Triển khai).
- Variable `STAGING_URL` = địa chỉ staging công khai của app.
- Variable `RAILWAY_APP_SERVICE` = `app`,
  `RAILWAY_MOCK_JIRA_SERVICE` = `mock-jira` (nếu tên service khác).

## Biến Railway cần đặt

Service `app`: Root Directory `/w8-starter`, Config File
`/w8-starter/railway.toml`. Service `mock-jira`: Root Directory
`/w8-starter`, Config File `/w8-starter/railway.mock-jira.toml`,
không tạo public domain.

Biến của `app` (đặt ở Railway Variables, không commit):

```text
APP_ENV=staging
AUTH_USERS_JSON={"pm-alpha": {"password": "<mật khẩu riêng>", "role": "pm", "projects": ["ALPHA"]}, "pm-alpha-2": {"password": "<mật khẩu riêng>", "role": "pm", "projects": ["ALPHA"]}, "viewer-alpha": {"password": "<mật khẩu riêng>", "role": "viewer", "projects": ["ALPHA"]}, "stakeholder-alpha": {"password": "<mật khẩu riêng>", "role": "stakeholder", "projects": ["ALPHA"]}, "admin": {"password": "<mật khẩu riêng>", "role": "admin", "projects": ["ALPHA", "BETA", "GAMMA"]}}
JWT_SECRET=<chuỗi bí mật dài riêng>
OPENAI_API_KEY=<khóa mới>
DATABASE_URL=<tham chiếu Postgres nội bộ của Railway>
MOCK_JIRA_URL=http://mock-jira.railway.internal:8001
HOST=0.0.0.0
SCHEDULE_WORKER=0
APP_VERSION=Tuần 8
DEPLOYMENT_RECORD_TOKEN=<cùng giá trị GitHub secret>
```

Biến của `mock-jira`: `SERVICE_ROLE=mock-jira`, `HOST=::`.
Tắt Auto deploy của hai service nếu muốn chỉ CI deploy sau khi kiểm
tra xanh. Sau deploy mở `<STAGING_URL>/health`, đăng nhập bằng tài
khoản staging, tạo một nháp ALPHA Sprint 12 ngày 2026-11-20 để kiểm
tra Jira/RAG, rồi xem trang Triển khai có sự kiện mới.

Quay lại bản cũ: trang Triển khai (quản trị) ghi lý do → **Quay lại
bản cũ** → xác nhận → làm theo hướng dẫn hiện ra (Railway Deployments
> bản commit cũ > Redeploy, hoặc revert trên GitHub rồi push để CI
deploy lại) → kiểm tra `/health`. Ứng dụng không giữ khóa Railway
nên không tự deploy thay quản trị và không báo thành công giả.

## Giới hạn nói thẳng

- Gửi báo cáo là gửi mô phỏng có ghi nhật ký; kit không có kênh
  email/chat thật. Jira là mock chỉ đọc; lịch tự tạo chỉ tạo bản chờ
  duyệt, bộ hẹn giờ nền bật bằng `SCHEDULE_WORKER=1`.
- Sao lưu trong app là ảnh chụp logic JSON (không chứa mật khẩu/băm
  mã làm mới); khôi phục thử nạp kho tạm. Sao lưu tự động/khôi phục
  thật của PostgreSQL staging do nhà cung cấp đảm nhiệm, cần bật và
  kiểm tra trên Railway.
- Tài khoản nền cấu hình bằng `AUTH_USERS_JSON`; quản trị chỉnh
  vai trò/project/khóa lưu kho và áp dụng ngay. SSO/MFA cơ bản ở Patch 11; chưa đồng bộ nhân sự tự động.
- Hỏi tài liệu dùng RAG pgvector khi kho tài liệu sẵn sàng, dự phòng
  manifest đúng project; xếp hạng có khớp từ khóa, citation kiểm
  bằng code, không nguồn thì từ chối.

## Patch 11, 12, 14, 15 — ngân hàng cơ bản

- **Patch 11 MFA/SSO:** tài khoản đặt `mfa_secret` trong
  `AUTH_USERS_JSON` phải nhập mã TOTP 6 số, mã đã dùng bị chặn phát
  lại. SSO OIDC bật bằng `OIDC_ISSUER`, `OIDC_CLIENT_ID`,
  `OIDC_REDIRECT_URI` (kèm `OIDC_CLIENT_SECRET` nếu nhà cung cấp yêu
  cầu), dùng PKCE + state ký hết hạn; chỉ subject/email đã đăng ký
  trong `sso_subjects` hoặc tên đăng nhập khớp tài khoản nội bộ mới
  được cấp phiên, quyền vẫn lấy từ hệ thống. Chưa đặt OIDC thì nút
  SSO ẩn và đăng nhập mật khẩu/MFA chạy như cũ.
- **Patch 12 bí mật/mã hóa/nhật ký:** `JWT_SECRET_PREVIOUS` giữ cửa
  sổ xoay khóa JWT; `DATA_ENCRYPTION_KEY` (base64 32 byte) mã hóa
  bình luận AES-256-GCM khi lưu, khóa cũ đọc chuyển tiếp bằng
  `DATA_ENCRYPTION_KEY_PREVIOUS`. Nhật ký gắn chuỗi băm từng dòng,
  trigger kho chặn sửa/xóa, quản trị kiểm tại
  `GET /audit-logs/verify-chain`.
- **Patch 14 giám sát/cảnh báo nâng cao:** xem mục “Giám sát nâng
  cao” ngay dưới đây.
- **Patch 15 lịch sử/quay lại:** lịch sử triển khai giữ phiên bản,
  commit, người, kết quả, log; quay lại bản cũ bắt buộc xác nhận +
  lý do, chọn bản thành công trước, ghi yêu cầu và hướng dẫn
  Redeploy/revert nguyên văn, không báo deploy giả.
- Patch 13 phần hàng đợi/tìm kiếm quy mô lớn và Patch 16 (tuân
  thủ/kiểm thử xâm nhập sâu) để sau theo quyết định phạm vi; phần
  bộ nhớ đệm nhẹ/chỉ mục phục vụ giám sát đã mô tả ở mục dưới.

## Giám sát nâng cao (chuẩn ngân hàng cơ bản)

Ba lớp ghi nhận nối với nhau bằng một mã truy vết duy nhất cho mỗi
yêu cầu (`request_id`, đồng thời là `X-Trace-Id`/`X-Request-Id` trả
về client), để từ một dòng nhật ký nghiệp vụ lần ra được sự kiện hệ
thống và lượt gọi AI tương ứng, và ngược lại:

- **Nhật ký nghiệp vụ (audit):** ai làm, hành động gì, trên đối
  tượng/project nào, kết quả thành công/bị chặn/thất bại, thời điểm,
  địa chỉ IP và chuỗi thiết bị/trình duyệt (User-Agent) của yêu cầu,
  lý do (bắt buộc ở các thao tác nhạy cảm như cấp/thu hồi quyền, từ
  chối, quay lại bản cũ; với lần bị chặn/thất bại ghi lý do chặn),
  giá trị **trước/sau** của các trường liên quan (ví dụ vai trò/
  project/trạng thái trước và sau khi đổi quyền) và **thời gian xử
  lý** của yêu cầu. Giá trị trước/sau chỉ gồm trường cần đối chiếu,
  đã che bí mật/dữ liệu cá nhân, không chép toàn bộ nội dung báo cáo
  hay thân yêu cầu. Nhật ký chỉ ghi thêm, gắn chuỗi băm từng dòng và
  trigger kho chặn sửa/xóa (Patch 12).
- **Nhật ký hệ thống:** sự kiện kỹ thuật theo mức
  (info/warning/error), thành phần phát sinh, mã trạng thái, thời
  gian xử lý, IP/thiết bị và cùng mã truy vết; log JSON không ghi
  Authorization, mật khẩu hay thân yêu cầu và luôn qua lớp che bí
  mật. Lỗi không lường trước trả thông báo chung kèm mã truy vết để
  đối chiếu, không lộ chi tiết nội bộ cho người dùng.
- **Đo lượt gọi AI:** mỗi lượt gọi mô hình ghi chức năng (hỏi tài
  liệu, soạn nháp...), model, người/project, mã truy vết, trạng thái
  và loại lỗi nếu hỏng, số token vào/ra/tổng, chi phí ước tính, độ
  trễ, số citation và có tìm thấy nguồn hay không. `GET /monitoring`
  (chỉ PM/quản trị) tổng hợp 24 giờ gần nhất: tổng token/chi phí,
  **tỉ lệ câu trả lời không có citation**, số và tỉ lệ **lỗi model**,
  độ trễ trung bình/p95/lớn nhất và **độ trễ, token, chi phí, lỗi
  tách theo từng chức năng**, kèm sự kiện hệ thống gần nhất.

**Cảnh báo** gộp thành mức cảnh báo/nghiêm trọng rõ ràng: tỉ lệ và số
lỗi máy chủ 5xx, độ trễ vượt ngưỡng, nhật ký bị chặn/thất bại và
đăng nhập sai/truy cập trái quyền tăng bất thường, dây chuyền triển
khai đỏ hoặc chạy quá lâu, sao lưu cũ/thất bại, Jira không phản hồi.
Ngưỡng có mẫu tối thiểu cho tỉ lệ lỗi để một lỗi lẻ trên ít yêu cầu
không thành cảnh báo tỉ lệ. Cảnh báo hiện trong ứng dụng (trang
Triển khai/thẻ Giám sát) để người vận hành xử lý; hệ thống không tự
sửa lỗi và chưa gửi cảnh báo ra email/chat/bên thứ ba.

**Bộ nhớ đệm nhẹ và chỉ mục:** các tổng hợp giám sát và truy vấn lặp
dùng bộ nhớ đệm nhẹ trong tiến trình có thời hạn hết hạn ngắn, khóa
theo phạm vi quyền/project để không lẫn dữ liệu giữa các project,
không đệm bí mật, phiên đăng nhập hay câu trả lời nhạy cảm; ghi dữ
liệu mới làm mới/hết hạn mục liên quan. Truy vấn nhật ký/sự kiện/AI
dựa trên chỉ mục theo thời gian, mã truy vết, người thực hiện, hành
động, project, mức sự kiện và chức năng AI, lọc/phân trang phía máy
chủ và tổng hợp bằng SQL thay vì tải toàn bảng.

**Giới hạn trung thực:** chi phí AI là **ước tính** từ số token nhà
cung cấp trả về và đơn giá cấu hình, không phải hóa đơn; lượt gọi
không có số token/đơn giá thì chi phí không xác định, không suy
diễn thành 0 đồng. Tỉ lệ không citation tính trên các lượt AI đã ghi
nhận và gồm cả lượt từ chối vì không có nguồn, nên phải đọc cùng số
lượt từ chối/lỗi chứ không kết luận một mình là chất lượng kém. IP/
thiết bị là dữ kiện truy vết, có thể là địa chỉ qua proxy/NAT nên
không dùng một mình để kết luận danh tính; quyền xem giám sát/nhật
ký giới hạn theo vai trò/project như phần phân quyền. Bộ nhớ đệm chỉ
trong một tiến trình (mất khi khởi động lại, không đồng bộ nhiều bản
chạy song song như Redis), chỉ mục giúp truy vấn nhanh ở quy mô hiện
tại chứ chưa thay kho log/chỉ số chuyên dụng, lưu trữ dài hạn và
chính sách xóa nhật ký theo hạn vẫn cần vận hành đặt riêng. Đây là
chuẩn giám sát cơ bản kiểu ngân hàng cho hệ thống nội bộ, chưa phải
hệ giám sát tập trung (SIEM/APM), chưa có cảnh báo trực 24/7 hay tự
động khắc phục.
