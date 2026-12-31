from pathlib import Path

HTML = Path(__file__).resolve().parents[1] / "app" / "static" / "index.html"


def _html():
    return HTML.read_text(encoding="utf-8")


def test_report_code_is_explicit_open_button():
    html = _html()
    assert 'class="openReport" data-open=' in html
    assert 'class="ghost openReportBtn" data-open=' in html
    assert ">Mở</button>" in html
    assert "Bấm mã báo cáo hoặc nút" in html


def test_open_report_loads_detail_and_scrolls():
    html = _html()
    assert "async function openReport(id, btn)" in html
    assert "`/reports/${encodeURIComponent(id)}`" in html
    assert '$("reportCard").scrollIntoView' in html
    assert "status === 401" in html
    assert "status === 403" in html
    assert "status === 404" in html


def test_reviewer_column_prefers_real_reviewer():
    html = _html()
    assert "r.reviewer_display || r.reviewer" in html
    assert 'r.assignee+" (được gán)"' in html


def test_bulk_approve_button_only_for_selected_awaiting():
    html = _html()
    # Chỉ bản chờ duyệt, PM/quản trị, không phải bản mình tạo.
    assert 'const pickable = r.status==="awaiting_review" && canManage() && !own' in html
    assert "btn.disabled = !canManage() || picked === 0" in html
    assert "updateBulkButton()" in html
    assert "Người tạo không tự duyệt báo cáo của mình" in html


def test_login_screen_separate_from_app_shell():
    """Patch 01: chưa đăng nhập chỉ thấy màn hình đăng nhập."""
    html = _html()
    assert 'id="loginScreen" class="login-screen"' in html
    assert 'id="appShell" class="app-shell" hidden' in html
    assert 'id="loginUsername"' in html
    assert 'id="loginPassword" type="password"' in html
    # Không điền sẵn mã/mật khẩu demo vào ô nhập.
    assert "token-demo" not in html
    assert 'value="pm-alpha' not in html


def test_shell_topbar_sidebar_footer_and_pages():
    """Patch 01: đầu trang toàn chiều rộng, thanh bên dưới đầu trang,
    chân trang, đủ 8 trang, biểu tượng kèm chữ ngắn."""
    html = _html()
    assert ".topbar{width:100%" in html
    # Thanh bên nằm trong app-body dưới topbar.
    assert html.index('class="topbar"') < html.index('class="app-body"')
    assert html.index('class="app-body"') < html.index('id="sidebar"')
    assert '$("sidebar").hidden = false' in html  # mặc định hiện sau đăng nhập
    assert 'class="footer"' in html
    for label in ("Tổng quan", "Báo cáo", "Hàng chờ duyệt", "Hỏi tài liệu",
                  "Người dùng", "Nhật ký", "Triển khai", "Bảo mật"):
        assert label in html, label
    for page in ("overview", "reports", "queue", "ask", "users", "logs",
                 "deploy", "security"):
        assert f'data-page="{page}"' in html, page


def test_shell_typography_and_states():
    """Patch 01: chữ 13-14px nhất quán, navy/trắng/xám, tải/trống/lỗi."""
    html = _html()
    assert "font-size:14px" in html
    assert "--navy:#102f4c" in html
    assert "Đang tải" in html          # trạng thái tải
    assert "Không có báo cáo nào khớp bộ lọc" in html  # trạng thái trống
    assert "stateHtml" in html         # trạng thái lỗi dùng chung
    assert "toast" in html             # thông báo thành công dùng chung
