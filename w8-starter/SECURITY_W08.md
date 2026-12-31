# Báo cáo bảo mật Tuần 8 — AI Delivery Assistant

## Nguyên tắc

Quyền do code máy chủ quyết định, không do mô hình AI tự từ chối và
không tin dữ kiện client tự khai. Nội dung tài liệu/Jira/câu hỏi là dữ
kiện không tin cậy. Bí mật không vào log/nhật ký/câu trả lời/bình
luận/file sao lưu.

## Đăng nhập và phiên

- Mật khẩu băm PBKDF2-HMAC-SHA256 có muối; tài khoản không tồn tại
  cũng tốn thời gian kiểm tương đương.
- JWT HS256 hết hạn 15 phút; mã làm mới 8 giờ xoay vòng, máy chủ chỉ
  lưu băm SHA-256; dùng lại mã cũ thu hồi cả phiên.
- Đăng xuất/thu hồi một/mọi phiên có hiệu lực ngay kể cả JWT chưa hết
  hạn. Đăng nhập sai 5 lần khóa tạm 5 phút (429 + Retry-After).
- Staging bắt buộc `APP_ENV=staging` + `AUTH_USERS_JSON` +
  `JWT_SECRET`; thiếu là không khởi động, tài khoản/bí mật demo không
  dùng được khi đã cấu hình. Dấu hiệu Railway cũng kích hoạt chế độ
  fail-closed này kể cả khi quên `APP_ENV`.
- Header an toàn trình duyệt (chống nhúng khung, nosniff, referrer,
  quyền thiết bị, CSP cơ bản, HSTS trên staging), tài liệu API tắt
  trên staging, giới hạn kích thước yêu cầu và giới hạn thao tác
  quá nhanh cho hỏi tài liệu/hỏi sprint/tool/tạo báo cáo (429 +
  Retry-After). Link log triển khai chỉ nhận HTTPS GitHub/Railway,
  chặn `javascript:`/`data:`; mã ghi triển khai so sánh hằng thời
  gian và phải đủ dài.

## Phân quyền

- Vai trò PM/nhân viên/bên liên quan/quản trị × project × trạng thái
  kiểm ở mọi API. Bên liên quan chỉ bản đã gửi, không hỏi tài liệu/
  gọi tool. Người tạo không tự duyệt/từ chối kể cả quản trị; duyệt
  hàng loạt kiểm từng bản; gán người duyệt không được là người tạo.
- Cấu hình nền `AUTH_USERS_JSON` giữ mật khẩu/quyền gốc; quản trị cấp/
  thu hồi vai trò/project kèm lý do lưu kho `user_overrides`, áp dụng
  ngay ở mọi yêu cầu (JWT cũ không giữ quyền cũ). Khóa tài khoản thu
  hồi mọi phiên và chặn đăng nhập. Không tự khóa/hạ quyền quản trị
  của mình, không xóa quản trị đang hoạt động cuối cùng.

## Dữ liệu, AI và tool

- Lọc project trong truy vấn nguồn (SQL pgvector `WHERE project_id`
  trước `ORDER BY/LIMIT`; manifest chỉ mục đúng project, kiểm lại
  từng tài liệu). Citation từng dòng; không nguồn từ chối; kiểm fact
  trước gửi chặn citation/claim không nguồn.
- Lệnh độc trong câu hỏi bị chặn 403; dòng lệnh độc trong tài liệu bị
  loại + gắn cờ. Xin khóa bí mật/mật khẩu/nội dung `.env` bị chặn.
  Che API key, bearer/JWT, mật khẩu, chuỗi kết nối, email, điện thoại,
  căn cước trong trả lời/log/nhật ký/bình luận; bình luận chứa bí mật
  bị chặn và không lưu.
- Tool Jira chỉ đọc; tạo/sửa/xóa issue và gửi qua tool bị chặn 403;
  tham số hỏng 422; project/filter quá rộng bị chặn; client tự khai
  quyền bị chặn `extra=forbid`.

## Nhật ký và log

- Nhật ký nghiệp vụ ghi đăng nhập/đăng xuất/thu hồi phiên, cấp/thu
  hồi/khóa quyền, tạo/trình/duyệt/từ chối/gửi, xuất file, hỏi tài
  liệu/tool bị chặn, sao lưu/khôi phục/quay lại; lọc thời gian/người/
  hành động/project/kết quả, xuất Excel theo quyền (quản trị toàn hệ
  thống, PM project mình + việc của mình).
- Log kỹ thuật JSON từng yêu cầu: thời gian, mức, mã truy vết
  (`trace_id` = `X-Trace-Id`), người thực hiện đã kiểm chữ ký JWT,
  method/path/status/latency; không ghi Authorization/body/mật khẩu,
  luôn qua che bí mật. Lỗi không lường trước trả thông báo chung kèm
  mã truy vết.

## Giám sát nâng cao và dữ kiện truy vết

- Nhật ký nghiệp vụ, nhật ký hệ thống và bản ghi lượt gọi AI dùng
  chung mã truy vết của yêu cầu. Nhật ký nghiệp vụ ghi IP, chuỗi
  thiết bị/trình duyệt, lý do, giá trị trước/sau của trường liên
  quan và thời gian xử lý; các giá trị này qua lớp che bí mật/dữ
  liệu cá nhân, không lưu mật khẩu, mã phiên, Authorization, thân
  yêu cầu hay toàn bộ nội dung nhạy cảm. Chỉ ghi thêm, chuỗi băm và
  trigger chặn sửa/xóa giữ tính toàn vẹn ở tầng kho.
- Giám sát AI ghi chức năng, model, người/project, mã truy vết,
  trạng thái/loại lỗi model, token vào/ra/tổng, chi phí ước tính, độ
  trễ, số citation/có nguồn hay không; tổng hợp tỉ lệ không
  citation, tỉ lệ lỗi model và độ trễ theo chức năng cho PM/quản trị.
  Chi phí chỉ là ước tính từ token nhà cung cấp trả về và đơn giá
  cấu hình; thiếu token/đơn giá thì không kết luận chi phí bằng 0.
- Cảnh báo theo ngưỡng (lỗi 5xx, độ trễ, bị chặn/thất bại, đăng nhập
  sai/trái quyền, dây chuyền, sao lưu, Jira) hiện trong ứng dụng;
  chưa gửi cảnh báo ra kênh ngoài và không tự khắc phục. Bộ nhớ đệm
  nhẹ có hết hạn, khóa theo phạm vi quyền/project, không đệm bí mật/
  phiên/câu trả lời nhạy cảm; chỉ mục theo thời gian, mã truy vết,
  người, hành động, project, mức sự kiện và chức năng AI phục vụ lọc
  phía máy chủ. IP/thiết bị có thể qua proxy/NAT nên chỉ là bằng
  chứng truy vết phụ trợ, không tự nó chứng minh danh tính; hạn lưu
  và xóa nhật ký dài hạn cần chính sách vận hành riêng, hệ thống
  chưa thay SIEM/APM tập trung hay trực cảnh báo 24/7.

## Triển khai và sao lưu

- CI quét bí mật (không `.env`/`reports.db`/khóa trong mã) và thư viện
  (`pip-audit`) trước đóng gói; deploy Railway chỉ branch `week8` khi
  có secret `RAILWAY_TOKEN`; kiểm tra `/health` sau deploy; ghi sự
  kiện triển khai bằng mã riêng `DEPLOYMENT_RECORD_TOKEN`.
- Sao lưu JSON không chứa mật khẩu/băm mã làm mới, có SHA-256 và số
  dòng; khôi phục thử vào kho tạm, không ghi đè kho đang chạy. Quay
  lại bản cũ cần xác nhận + lý do, ghi yêu cầu và hướng dẫn
  Redeploy/revert; không báo thành công giả.

## Kiểm chứng bảo mật

Phía môi trường: security eval SEC-01..SEC-10 **10/10 PASS**, pytest
**178 passed** (gồm trái quyền, tự duyệt, phiên hết hạn/thu hồi, xuất
chéo project, tool ghi Jira, lệnh độc, xin bí mật, khóa tài khoản,
nhật ký/log che bí mật). Chờ chạy lại trên máy học viên và staging;
số staging/CI ghi sau khi đẩy branch `week8`.

## Việc vận hành còn lại

Đổi khóa AI đã từng xuất hiện trong trao đổi theo thứ tự tạo khóa mới
→ cập nhật nơi chạy → kiểm tra tạo nháp → thu hồi khóa cũ; đặt biến
staging theo `README_W8.md`; bật sao lưu tự động PostgreSQL trên nhà
cung cấp và thử khôi phục; thu hẹp quyền truy cập công khai của cơ sở
dữ liệu staging nếu còn mở.
