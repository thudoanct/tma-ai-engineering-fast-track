# Bài nộp Tuần 8 — AI Delivery Assistant hoàn chỉnh

## Tóm tắt

Hoàn thiện hệ thống hỗ trợ PM giao dự án gồm F01 hỏi đáp tài liệu có
trích dẫn, F02 phân tích sprint từ mock Jira chỉ đọc, F03 soạn nháp
báo cáo tuần từ bằng chứng, F04 PM khác duyệt mới gửi. Tuần 8 bổ sung
giao diện nội bộ 8 trang, đăng nhập JWT có hết hạn/thu hồi, phân
quyền vai trò/project/trạng thái, tách người tạo/người duyệt, nhật ký
nghiệp vụ toàn hệ thống, quản trị người dùng, trang triển khai CI/CD,
sao lưu/khôi phục thử, kiểm thử hiệu năng và khả năng truy cập.

## Đã làm theo từng mảng

- **Tổng quan/Báo cáo/Hàng chờ:** số đếm toàn kho theo quyền, việc hôm
  nay, danh sách lọc/tìm/sắp xếp/phân trang phía máy chủ, chi tiết +
  vòng đời một màn hình, duyệt hàng loạt có xác nhận, Excel theo bộ
  lọc, in/PDF, bình luận, lịch tự tạo chỉ tạo bản chờ duyệt.
- **Bằng chứng:** năm mục báo cáo, panel Jira chỉ đọc + citation +
  phần thiếu, lỗi một phần vẫn ra nháp ghi rõ thiếu, kiểm tra dữ kiện
  mới/tạo lại chỉ khi nháp hoặc bị từ chối, từ chối bắt buộc lý do.
- **Hỏi tài liệu + bảo mật AI (F01):** citation từng dòng, lọc quyền
  trong truy vấn nguồn, không nguồn từ chối, lệnh độc trong câu
  hỏi/tài liệu bị loại/chặn, xin bí mật bị chặn, che bí mật/dữ liệu
  cá nhân, tool Jira chỉ đọc.
- **Trợ lý sprint (F02):** hỏi câu tự nhiên về sức khỏe sprint, việc
  quá hạn/bị chặn, chi tiết issue và tải việc theo người; quyền lấy
  từ phiên đăng nhập, code chặn trái quyền trước khi gọi Jira,
  Python tính số, bằng chứng issue và dấu vết tool chỉ đọc hiện rõ;
  yêu cầu ghi Jira/xin bí mật/lệnh độc bị chặn.
- **Trung tâm chất lượng:** trang Triển khai gom bản đồ Tuần 1-8 vào
  F01-F04, kết quả SEC/workflow/cổng duyệt/lỗi gài, sẵn sàng vận
  hành API/kho/Jira/tài liệu/triển khai/sao lưu, giám sát AI và kịch
  bản demo nguyên văn; PM chỉ xem số liệu project thuộc quyền, quản
  trị xem toàn hệ thống.
- **Đăng nhập/phân quyền:** mật khẩu băm PBKDF2, JWT 15 phút, mã làm
  mới 8 giờ xoay vòng lưu băm, thu hồi phiên ngay, khóa đăng nhập sai,
  người tạo không tự duyệt/từ chối, bên liên quan chỉ bản đã gửi.
- **Nhật ký/quản trị (Patch 07):** nhật ký toàn hệ thống lọc thời
  gian/người/hành động/project/kết quả/tìm mã, log JSON có mã truy vết
  đã che bí mật, trang Người dùng hiện vai trò/project/trạng thái/
  phiên, quản trị cấp/thu hồi quyền kèm lý do áp dụng ngay và lưu kho,
  khóa tài khoản thu hồi phiên, xuất ma trận quyền Excel.
- **Triển khai (Patch 08):** trang Triển khai hiện 8 bước CI/CD,
  phiên bản/commit/thời gian/người đẩy/kết quả/link log, cảnh báo dây
  chuyền đỏ/Jira/sao lưu, sao lưu JSON + khôi phục thử kho tạm, quay
  lại bản cũ có xác nhận kèm lệnh thực hiện. CI `w8-ci` lint → test →
  eval → quét bí mật/thư viện → đóng gói → deploy Railway chỉ khi có
  secret → health sau deploy → ghi sự kiện triển khai.
- **Giám sát nâng cao (Patch 14 mở rộng):** nhật ký nghiệp vụ, nhật
  ký hệ thống và lượt gọi AI nối bằng một mã truy vết cho mỗi yêu
  cầu; mỗi dòng ghi người thực hiện, IP/thiết bị, lý do, giá trị
  trước/sau đã che bí mật và thời gian xử lý. `GET /monitoring` tổng
  hợp token/chi phí AI ước tính, tỉ lệ trả lời không citation, lỗi
  model, độ trễ trung bình/p95 và theo từng chức năng, sự kiện hệ
  thống gần nhất; cảnh báo theo ngưỡng cho lỗi 5xx, độ trễ, nhật ký
  bị chặn/thất bại, đăng nhập sai, dây chuyền đỏ, sao lưu và Jira.
  Bộ nhớ đệm nhẹ có hết hạn theo phạm vi quyền/project và chỉ mục
  theo thời gian/mã truy vết/người/hành động/project/chức năng giúp
  lọc, phân trang và tổng hợp phía máy chủ. Giới hạn: chi phí là ước
  tính theo token/đơn giá cấu hình, không phải hóa đơn; tỉ lệ không
  citation gồm cả lượt từ chối không nguồn; cảnh báo chỉ trong ứng
  dụng, chưa gửi ra ngoài/tự khắc phục; bộ nhớ đệm một tiến trình,
  chưa phải Redis/SIEM/APM tập trung.
- **Kiểm thử (Patch 09):** hành trình trọn đăng nhập → gửi → nhật ký
  → Excel, hiệu năng kho 3.000 bản, bàn phím/nhãn/tương phản/thông
  báo lỗi, test hồi quy cho lỗi cũ.

## Số kiểm chứng

Phía môi trường làm việc: pytest **178 passed**; security eval
**10/10**; workflow **10/10**, cổng duyệt gửi **7/7**, lỗi gài
**3/3**; kiểm tra đường thật API + mock Jira **43/43 PASS**; hiệu
năng kho giả lập 3.000 báo cáo: danh sách lọc 0,017s, nhật ký
0,076s, Excel 0,142s.

**Chờ số máy học viên và staging:** chạy lại `python -m pytest -q`,
`python scripts/run_security_eval.py`,
`python scripts/run_workflow_eval.py`,
`python scripts/evaluate_workflow.py`,
`python scripts/run_all_checks.py` và ghi số thật kèm link CI/staging
sau khi đẩy branch `week8`. Chưa ghi số máy học viên/staging vào bài
này vì chưa chạy.

## Demo nguyên văn

Đăng nhập `pm-alpha`/`Demo@Alpha1` (demo local) → Báo cáo: ALPHA,
Sprint 12, ngày 2026-11-20 → Tạo nháp → Trình duyệt → tự Duyệt bị
khóa → đăng nhập `pm-alpha-2`/`Demo@Alpha2` duyệt ở Hàng chờ →
`pm-alpha` gửi. Trợ lý AI: F01 bấm ba câu mẫu có nguồn/không
nguồn/lệnh độc; F02 bấm Sức khỏe sprint, Trái quyền BETA và Ghi
Jira bị chặn. Triển khai mở Trung tâm chất lượng và giám sát AI. Đăng nhập `admin`/`Demo@Admin1`: cấp thêm BETA cho
`viewer-alpha` kèm lý do rồi đặt lại, xuất ma trận quyền; Nhật ký lọc
hành động `approved`; Triển khai sao lưu ngay + khôi phục thử. Lệnh
chạy/push/CI/deploy nguyên văn ở `README_W8.md`.

## Giới hạn

Gửi mô phỏng, mock Jira chỉ đọc, SSO/MFA cơ bản khi cấu hình, chưa email thật; sao lưu app
là ảnh chụp logic JSON và khôi phục thử kho tạm, sao lưu tự động
PostgreSQL staging cần bật trên nhà cung cấp; quay lại bản cũ ghi yêu
cầu có xác nhận và hướng dẫn Redeploy/revert, ứng dụng không tự
deploy thay quản trị.
