"""Test Patch 11 (module độc lập): TOTP RFC 6238 + OIDC config/state/claims.

Chỉ kiểm app/services/mfa_sso.py, không cần máy chủ, mạng hay kho dữ
liệu. Số đối chiếu TOTP lấy từ bảng vector trong RFC 6238 Phụ lục B.
"""
import base64
from urllib.parse import parse_qs, urlparse

import pytest

from app.services import mfa_sso
from app.services.mfa_sso import MfaSsoError

# Khóa vector RFC 6238: chuỗi ASCII, mã hóa base32 để đưa vào module.
SHA1_SECRET = base64.b32encode(b"12345678901234567890").decode()
SHA256_SECRET = base64.b32encode(
    b"12345678901234567890123456789012").decode()
SHA512_SECRET = base64.b32encode(
    b"1234567890123456789012345678901234567890123456789012345678901234"
).decode()
STATE_SECRET = "bi-mat-ky-state-oidc-du-dai-de-test"


def _config(**overrides):
    env = {
        "OIDC_ISSUER": "https://idp.example.com/realms/demo",
        "OIDC_CLIENT_ID": "ai-delivery-assistant",
        "OIDC_CLIENT_SECRET": "bi-mat-ung-dung-khong-in-ra",
        "OIDC_REDIRECT_URI": "https://app.example.com/auth/oidc/callback",
    }
    env.update(overrides)
    return mfa_sso.load_oidc_config(env)


# --- TOTP: đúng vector RFC 6238, cửa sổ lệch, chống phát lại ---

@pytest.mark.parametrize("timestamp,expected", [
    (59, "94287082"),
    (1111111109, "07081804"),
    (1111111111, "14050471"),
    (1234567890, "89005924"),
    (2000000000, "69279037"),
    (20000000000, "65353130"),
])
def test_patch11_totp_matches_rfc6238_sha1_vectors(timestamp, expected):
    assert mfa_sso.totp_at(SHA1_SECRET, timestamp, digits=8) == expected


def test_patch11_totp_matches_rfc6238_sha256_sha512_vectors():
    assert mfa_sso.totp_at(SHA256_SECRET, 59, digits=8,
                           algorithm="sha256") == "46119246"
    assert mfa_sso.totp_at(SHA512_SECRET, 59, digits=8,
                           algorithm="sha512") == "90693936"
    # Mã 6 số là 6 số cuối của mã 8 số cùng chu kỳ, giữ số 0 đầu.
    assert mfa_sso.totp_at(SHA1_SECRET, 1111111109) == "081804"


def test_patch11_totp_generate_secret_and_provisioning_uri():
    secret = mfa_sso.generate_totp_secret()
    assert len(mfa_sso.normalize_totp_secret(secret)) == 20
    assert secret == secret.upper() and "=" not in secret
    assert mfa_sso.generate_totp_secret() != secret
    with pytest.raises(MfaSsoError):
        mfa_sso.generate_totp_secret(8)

    uri = mfa_sso.totp_provisioning_uri(secret, "pm-alpha")
    parsed = urlparse(uri)
    query = parse_qs(parsed.query)
    assert parsed.scheme == "otpauth" and parsed.netloc == "totp"
    assert "pm-alpha" in parsed.path
    assert query["secret"] == [secret]
    assert query["issuer"] == ["AI Delivery Assistant"]
    assert query["algorithm"] == ["SHA1"]
    assert query["digits"] == ["6"] and query["period"] == ["30"]


def test_patch11_totp_verify_window_replay_and_bad_input():
    secret = mfa_sso.generate_totp_secret()
    moment = 1_700_000_000
    code = mfa_sso.totp_at(secret, moment)
    counter = moment // 30
    # Đúng chu kỳ và lệch một chu kỳ (đồng hồ điện thoại nhanh/chậm).
    assert mfa_sso.verify_totp(secret, code, moment)
    assert mfa_sso.verify_totp(secret, code, moment + 30, window=1)
    assert not mfa_sso.verify_totp(secret, code, moment + 30, window=0)
    assert not mfa_sso.verify_totp(secret, code, moment + 90, window=1)
    # Người dùng gõ mã có khoảng trắng vẫn nhận.
    spaced = f"{code[:3]} {code[3:]}"
    assert mfa_sso.verify_totp(secret, spaced, moment)
    # Chống phát lại: bộ đếm đã dùng rồi thì mã đúng cũng bị từ chối.
    assert mfa_sso.verify_totp_counter(secret, code, moment) == counter
    assert mfa_sso.verify_totp_counter(
        secret, code, moment, last_used_counter=counter) is None
    assert mfa_sso.verify_totp_counter(
        secret, code, moment, last_used_counter=counter - 1) == counter
    # Sai số, sai khuôn: trả False/None, không ném lỗi.
    wrong = "000000" if code != "000000" else "111111"
    assert not mfa_sso.verify_totp(secret, wrong, moment)
    assert not mfa_sso.verify_totp(secret, "12ab56", moment)
    assert not mfa_sso.verify_totp(secret, "", moment)
    # Khóa lưu dạng chữ thường có gạch ngang vẫn kiểm được; khóa hỏng báo lỗi.
    messy = "-".join(secret.lower()[i:i + 4]
                     for i in range(0, len(secret), 4))
    assert mfa_sso.verify_totp(messy, code, moment)
    with pytest.raises(MfaSsoError):
        mfa_sso.totp_at("khong-phai-base32!", moment)
    with pytest.raises(MfaSsoError):
        mfa_sso.totp_at(secret, moment, digits=5)
    with pytest.raises(MfaSsoError):
        mfa_sso.verify_totp(secret, code, moment, window=99)


# --- OIDC: nạp cấu hình, discovery, state ký HMAC, URL ủy quyền ---

def test_patch11_oidc_config_env_off_partial_and_full():
    assert mfa_sso.load_oidc_config({}) is None
    with pytest.raises(MfaSsoError, match="OIDC_CLIENT_ID"):
        mfa_sso.load_oidc_config({"OIDC_ISSUER": "https://idp.example.com"})

    config = _config(OIDC_SCOPES="profile,email",
                     OIDC_USERNAME_CLAIMS="email,preferred_username")
    assert config.issuer == "https://idp.example.com/realms/demo"
    assert config.scopes == ("openid", "profile", "email")
    assert config.username_claims == ("email", "preferred_username")
    assert config.discovery_url.endswith(
        "/.well-known/openid-configuration")
    assert config.resolved_authorization_endpoint == (
        "https://idp.example.com/realms/demo/authorize")
    assert config.resolved_jwks_uri.endswith("/.well-known/jwks.json")
    # Bí mật ứng dụng không lộ khi in cấu hình ra log.
    assert "bi-mat-ung-dung-khong-in-ra" not in repr(config)

    explicit = _config(
        OIDC_AUTHORIZATION_ENDPOINT="https://idp.example.com/oauth2/authorize",
        OIDC_TOKEN_ENDPOINT="https://idp.example.com/oauth2/token",
        OIDC_JWKS_URI="https://idp.example.com/oauth2/jwks")
    assert explicit.resolved_token_endpoint.endswith("/oauth2/token")
    assert explicit.resolved_jwks_uri.endswith("/oauth2/jwks")


def test_patch11_oidc_config_rejects_unsafe_urls():
    # http ngoài máy local bị chặn; http localhost cho kiểm thử thì được.
    with pytest.raises(MfaSsoError, match="https"):
        _config(OIDC_ISSUER="http://idp.example.com")
    local = _config(OIDC_ISSUER="http://localhost:8080",
                    OIDC_REDIRECT_URI="http://127.0.0.1:8000/auth/callback")
    assert local.issuer == "http://localhost:8080"
    with pytest.raises(MfaSsoError):
        _config(OIDC_REDIRECT_URI="khong-phai-url")
    with pytest.raises(MfaSsoError):
        _config(OIDC_ISSUER="https://idp.example.com?x=1")


def test_patch11_oidc_config_from_discovery():
    discovery = {
        "issuer": "https://idp.example.com/realms/demo",
        "authorization_endpoint": "https://idp.example.com/realms/demo/auth",
        "token_endpoint": "https://idp.example.com/realms/demo/token",
        "userinfo_endpoint": "https://idp.example.com/realms/demo/userinfo",
        "jwks_uri": "https://idp.example.com/realms/demo/certs",
    }
    config = mfa_sso.oidc_config_from_discovery(
        discovery, client_id="ai-delivery-assistant",
        redirect_uri="https://app.example.com/auth/oidc/callback",
        expected_issuer="https://idp.example.com/realms/demo")
    assert config.resolved_authorization_endpoint.endswith("/auth")
    assert config.resolved_userinfo_endpoint.endswith("/userinfo")
    with pytest.raises(MfaSsoError, match="không khớp"):
        mfa_sso.oidc_config_from_discovery(
            discovery, client_id="x",
            redirect_uri="https://app.example.com/cb",
            expected_issuer="https://idp-khac.example.com")
    with pytest.raises(MfaSsoError, match="thiếu"):
        mfa_sso.oidc_config_from_discovery(
            {"issuer": "https://idp.example.com"}, client_id="x",
            redirect_uri="https://app.example.com/cb")


def test_patch11_oidc_state_signed_expiring_and_return_to_guard():
    state, nonce = mfa_sso.create_oidc_state(
        STATE_SECRET, ttl_seconds=600, now=1000, return_to="/reports")
    checked = mfa_sso.verify_oidc_state(state, STATE_SECRET, now=1200)
    assert checked.nonce == nonce and checked.return_to == "/reports"
    assert checked.issued_at == 1000 and checked.expires_at == 1600
    # Mỗi luồng một nonce khác nhau.
    _, other_nonce = mfa_sso.create_oidc_state(STATE_SECRET, now=1000)
    assert other_nonce != nonce

    body, signature = state.split(".")
    tampered_body = ("A" if body[0] != "A" else "B") + body[1:]
    with pytest.raises(MfaSsoError):
        mfa_sso.verify_oidc_state(f"{tampered_body}.{signature}",
                                  STATE_SECRET, now=1200)
    with pytest.raises(MfaSsoError):
        mfa_sso.verify_oidc_state(state, "bi-mat-khac-du-dai-de-ky", now=1200)
    with pytest.raises(MfaSsoError, match="hết hạn"):
        mfa_sso.verify_oidc_state(state, STATE_SECRET, now=1600)
    with pytest.raises(MfaSsoError):
        mfa_sso.verify_oidc_state("khong-co-dau-cham", STATE_SECRET, now=1200)
    with pytest.raises(MfaSsoError, match="16 ký tự"):
        mfa_sso.create_oidc_state("ngan", now=1000)
    # Chặn chuyển hướng mở qua trang quay về.
    for evil in ("https://trang-gia.example", "//trang-gia.example",
                 "/\\trang-gia.example"):
        with pytest.raises(MfaSsoError, match="nội bộ"):
            mfa_sso.create_oidc_state(STATE_SECRET, now=1000,
                                      return_to=evil)


def test_patch11_oidc_authorization_url_and_pkce():
    config = _config()
    state, nonce = mfa_sso.create_oidc_state(STATE_SECRET, now=1000)
    verifier, challenge = mfa_sso.generate_pkce_pair()
    assert 43 <= len(verifier) <= 128
    assert mfa_sso.code_challenge_s256(verifier) == challenge
    with pytest.raises(MfaSsoError):
        mfa_sso.code_challenge_s256("ngan")

    url = mfa_sso.build_authorization_url(
        config, state=state, nonce=nonce, code_challenge=challenge)
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    assert parsed.scheme == "https" and parsed.path.endswith("/authorize")
    assert query["response_type"] == ["code"]
    assert query["client_id"] == ["ai-delivery-assistant"]
    assert query["redirect_uri"] == [
        "https://app.example.com/auth/oidc/callback"]
    assert query["scope"] == ["openid profile email"]
    assert query["state"] == [state] and query["nonce"] == [nonce]
    assert query["code_challenge"] == [challenge]
    assert query["code_challenge_method"] == ["S256"]

    with pytest.raises(MfaSsoError, match="state và nonce"):
        mfa_sso.build_authorization_url(config, state="", nonce=nonce)


# --- Ánh xạ claims sang tên đăng nhập nội bộ ---

ALLOWED = ["pm-alpha", "pm-beta", "viewer-alpha", "admin"]


def test_patch11_username_from_claims_preferred_and_email():
    # preferred_username khớp tài khoản có sẵn, giữ cách viết nội bộ.
    assert mfa_sso.username_from_claims(
        {"preferred_username": "PM-Alpha", "sub": "123"},
        allowed_usernames=ALLOWED) == "pm-alpha"
    # Tên dạng email nội bộ: phần trước @, dấu chấm thành gạch ngang.
    assert mfa_sso.username_from_claims(
        {"preferred_username": "pm.beta@cong-ty.example"},
        allowed_usernames=ALLOWED) == "pm-beta"
    # Email đã xác minh mới được dùng để ánh xạ.
    assert mfa_sso.username_from_claims(
        {"email": "viewer.alpha@cong-ty.example", "email_verified": True},
        allowed_usernames=ALLOWED) == "viewer-alpha"
    assert mfa_sso.username_from_claims(
        {"email": "admin@cong-ty.example", "email_verified": "true"},
        allowed_usernames=ALLOWED) == "admin"


def test_patch11_username_from_claims_rejects_untrusted_or_unknown():
    # Email chưa xác minh: không ánh xạ, dù trùng tên quản trị.
    assert mfa_sso.username_from_claims(
        {"email": "admin@cong-ty.example", "email_verified": False},
        allowed_usernames=ALLOWED) is None
    assert mfa_sso.username_from_claims(
        {"email": "admin@cong-ty.example"},
        allowed_usernames=ALLOWED) is None
    # Người lạ ở IdP không tự thành tài khoản nội bộ.
    assert mfa_sso.username_from_claims(
        {"preferred_username": "nguoi-la", "sub": "999"},
        allowed_usernames=ALLOWED) is None
    # Claims rỗng/sai khuôn/ký tự lạ đều trả None.
    assert mfa_sso.username_from_claims({}, allowed_usernames=ALLOWED) is None
    assert mfa_sso.username_from_claims(None) is None
    assert mfa_sso.username_from_claims(
        {"preferred_username": "../admin"}) is None
    # Không truyền danh sách tài khoản: trả tên đã chuẩn hóa.
    assert mfa_sso.username_from_claims(
        {"preferred_username": "  PM-Gamma "}) == "pm-gamma"
    # Thứ tự claim tùy cấu hình IdP được tôn trọng.
    assert mfa_sso.username_from_claims(
        {"preferred_username": "pm-alpha",
         "email": "pm-beta@cong-ty.example", "email_verified": True},
        allowed_usernames=ALLOWED,
        username_claims=("email", "preferred_username")) == "pm-beta"
