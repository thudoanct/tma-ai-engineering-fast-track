"""Xác thực hai lớp TOTP + đăng nhập một lần OIDC (Patch 11).

Module độc lập, chỉ dùng thư viện chuẩn, không chạm cơ sở dữ liệu,
không tự cấp phiên hay quyền. Tầng tích hợp (app/main.py) gọi các
hàm ở đây rồi tự quyết định cấp phiên theo vai trò/project đã lưu:

1. MFA bằng mã một lần theo thời gian (TOTP, RFC 6238): máy chủ sinh
   khóa bí mật riêng cho từng tài khoản, người dùng quét mã QR
   (provisioning URI) vào ứng dụng xác thực (Google Authenticator,
   Microsoft Authenticator...). Mỗi 30 giây ứng dụng hiện một mã 6
   số; máy chủ tính lại mã kỳ vọng và so hằng thời gian. Tầng tích
   hợp phải lưu khóa bí mật ở nơi an toàn và lưu bộ đếm
   (counter) đã dùng gần nhất để chặn dùng lại cùng một mã
   (chống phát lại — replay).
2. SSO qua OpenID Connect (OIDC): cấu hình nhà cung cấp danh tính
   (IdP) qua biến môi trường, sinh tham số ``state`` ký HMAC-SHA256
   có hết hạn để chống giả mạo yêu cầu quay về (CSRF trên luồng
   đăng nhập), dựng URL chuyển người dùng sang IdP (kèm PKCE S256),
   và ánh xạ claims đã kiểm chứng sang tên đăng nhập nội bộ.

Ranh giới an toàn — module này KHÔNG làm các việc sau, tầng tích
hợp bắt buộc phải làm trước khi cấp phiên:
- Đổi mã ủy quyền (authorization code) lấy token tại token endpoint
  bằng kết nối máy chủ-tới-máy chủ, kèm code_verifier của PKCE.
- Kiểm chữ ký ID token bằng khóa công khai JWKS của IdP, kiểm
  ``iss``/``aud``/``exp``/``nonce``. Chỉ claims lấy từ ID token đã
  kiểm chữ ký (hoặc userinfo endpoint gọi bằng access token) mới
  được đưa vào ``username_from_claims``; claims chưa kiểm chứng là
  dữ kiện không tin cậy, ai cũng tự khai được.
- Ánh xạ ra tên đăng nhập không tự tạo tài khoản và không tự cấp
  vai trò/project: tên phải khớp tài khoản đã có (truyền
  ``allowed_usernames``), quyền vẫn lấy từ kho tài khoản nội bộ.

Cấu hình OIDC qua biến môi trường (không commit .env):
    OIDC_ISSUER=https://idp.example.com
    OIDC_CLIENT_ID=<mã ứng dụng đăng ký với IdP>
    OIDC_CLIENT_SECRET=<bí mật ứng dụng, nếu IdP cấp>
    OIDC_REDIRECT_URI=https://app.example.com/auth/oidc/callback
    OIDC_AUTHORIZATION_ENDPOINT=... (tùy chọn, lấy từ discovery)
    OIDC_TOKEN_ENDPOINT=...         (tùy chọn)
    OIDC_USERINFO_ENDPOINT=...      (tùy chọn)
    OIDC_JWKS_URI=...               (tùy chọn)
    OIDC_SCOPES="openid profile email"   (tùy chọn)
    OIDC_USERNAME_CLAIMS="preferred_username,email,sub" (tùy chọn)
Thiếu cả ba biến chính thì SSO coi như tắt (trả None), đăng nhập
mật khẩu + TOTP vẫn chạy. Đặt dở dang thì báo lỗi ngay khi nạp cấu
hình thay vì hỏng giữa luồng đăng nhập. Endpoint không đặt sẽ suy
theo đường dẫn thông dụng dưới issuer; nên đặt giá trị thật lấy từ
tài liệu discovery của IdP (``oidc_config_from_discovery``).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import struct
import time
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, quote, urlencode, urlparse

__all__ = [
    "MfaSsoError",
    "OidcConfig",
    "OidcState",
    "build_authorization_url",
    "code_challenge_s256",
    "create_oidc_state",
    "generate_pkce_pair",
    "generate_totp_secret",
    "hotp",
    "load_oidc_config",
    "normalize_totp_secret",
    "oidc_config_from_discovery",
    "totp_at",
    "totp_provisioning_uri",
    "username_from_claims",
    "verify_oidc_state",
    "verify_totp",
    "verify_totp_counter",
]


class MfaSsoError(ValueError):
    """Cấu hình/state/khóa TOTP không hợp lệ (tầng API trả 400/401)."""


# --- TOTP (RFC 6238) trên nền HOTP (RFC 4226) ---

_TOTP_ALGORITHMS = {"sha1": hashlib.sha1, "sha256": hashlib.sha256,
                    "sha512": hashlib.sha512}
_BASE32_ALPHABET = re.compile(r"^[A-Z2-7]+$")


def generate_totp_secret(num_bytes: int = 20) -> str:
    """Sinh khóa bí mật TOTP ngẫu nhiên, mã hóa base32 không đệm.

    20 byte = 160 bit là mức RFC 4226 khuyến nghị cho HMAC-SHA1.
    Trả chuỗi chữ hoa A-Z2-7 để ứng dụng xác thực nhập/quét được.
    """
    if num_bytes < 16:
        raise MfaSsoError("Khóa bí mật TOTP phải dài ít nhất 16 byte")
    raw = secrets.token_bytes(num_bytes)
    return base64.b32encode(raw).decode("ascii").rstrip("=")


def normalize_totp_secret(secret: str) -> bytes:
    """Chuẩn hóa khóa base32 người dùng/kho lưu trữ đưa vào thành byte.

    Chấp nhận chữ thường, khoảng trắng, dấu gạch ngang và đệm "="
    thừa/thiếu. Sai khuôn thì MfaSsoError, không lặng lẽ tính sai mã.
    """
    if not isinstance(secret, str):
        raise MfaSsoError("Khóa bí mật TOTP phải là chuỗi base32")
    cleaned = re.sub(r"[\s\-]", "", secret).upper().rstrip("=")
    if not cleaned or not _BASE32_ALPHABET.match(cleaned):
        raise MfaSsoError("Khóa bí mật TOTP không phải base32 hợp lệ")
    padding = "=" * (-len(cleaned) % 8)
    try:
        raw = base64.b32decode(cleaned + padding)
    except (ValueError, TypeError) as exc:
        raise MfaSsoError("Khóa bí mật TOTP không giải mã được") from exc
    if len(raw) < 10:
        raise MfaSsoError("Khóa bí mật TOTP quá ngắn")
    return raw


def _check_totp_params(digits: int, period: int, algorithm: str) -> str:
    if digits not in (6, 7, 8):
        raise MfaSsoError("Số chữ số TOTP phải là 6, 7 hoặc 8")
    if period <= 0:
        raise MfaSsoError("Chu kỳ TOTP phải lớn hơn 0 giây")
    name = str(algorithm).lower().replace("-", "")
    if name not in _TOTP_ALGORITHMS:
        raise MfaSsoError("Thuật toán TOTP chỉ nhận sha1, sha256, sha512")
    return name


def hotp(secret: str, counter: int, *, digits: int = 6,
         algorithm: str = "sha1") -> str:
    """Mã HOTP cho một bộ đếm cụ thể (RFC 4226), đệm số 0 bên trái."""
    name = _check_totp_params(digits, 30, algorithm)
    if counter < 0:
        raise MfaSsoError("Bộ đếm HOTP không được âm")
    digest = hmac.new(normalize_totp_secret(secret),
                      struct.pack(">Q", int(counter)),
                      _TOTP_ALGORITHMS[name]).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % (10 ** digits)).zfill(digits)


def totp_at(secret: str, timestamp: float | None = None, *,
            digits: int = 6, period: int = 30,
            algorithm: str = "sha1") -> str:
    """Mã TOTP tại thời điểm ``timestamp`` (epoch giây, mặc định bây giờ)."""
    _check_totp_params(digits, period, algorithm)
    moment = time.time() if timestamp is None else float(timestamp)
    if moment < 0:
        raise MfaSsoError("Thời điểm TOTP không được âm")
    return hotp(secret, int(moment // period), digits=digits,
                algorithm=algorithm)


def verify_totp_counter(secret: str, code: str,
                        timestamp: float | None = None, *,
                        digits: int = 6, period: int = 30, window: int = 1,
                        algorithm: str = "sha1",
                        last_used_counter: int | None = None) -> int | None:
    """Kiểm mã TOTP, trả bộ đếm khớp hoặc None nếu sai/hết hiệu lực.

    ``window=1`` chấp nhận mã của chu kỳ trước/sau để lệch đồng hồ
    nhẹ giữa điện thoại và máy chủ. Truyền ``last_used_counter`` là
    bộ đếm đã dùng thành công gần nhất: mã thuộc bộ đếm cũ hơn hoặc
    bằng sẽ bị từ chối dù đúng số, chặn dùng lại mã đã lộ trong
    cùng chu kỳ (phát lại). Tầng tích hợp lưu bộ đếm trả về sau mỗi
    lần kiểm đạt. So mã bằng hmac.compare_digest (hằng thời gian).
    """
    _check_totp_params(digits, period, algorithm)
    if window < 0 or window > 5:
        raise MfaSsoError("Cửa sổ lệch chu kỳ TOTP phải từ 0 đến 5")
    cleaned = re.sub(r"[\s\-]", "", str(code or ""))
    if len(cleaned) != digits or not cleaned.isdigit():
        return None
    moment = time.time() if timestamp is None else float(timestamp)
    if moment < 0:
        return None
    current = int(moment // period)
    matched: int | None = None
    for counter in range(current - window, current + window + 1):
        if counter < 0:
            continue
        expected = hotp(secret, counter, digits=digits, algorithm=algorithm)
        if hmac.compare_digest(expected, cleaned):
            matched = counter
    if matched is None:
        return None
    if last_used_counter is not None and matched <= int(last_used_counter):
        return None
    return matched


def verify_totp(secret: str, code: str, timestamp: float | None = None, *,
                digits: int = 6, period: int = 30, window: int = 1,
                algorithm: str = "sha1",
                last_used_counter: int | None = None) -> bool:
    """Bản rút gọn của verify_totp_counter khi chỉ cần đạt/không đạt."""
    return verify_totp_counter(
        secret, code, timestamp, digits=digits, period=period,
        window=window, algorithm=algorithm,
        last_used_counter=last_used_counter) is not None


def totp_provisioning_uri(secret: str, account_name: str, *,
                          issuer: str = "AI Delivery Assistant",
                          digits: int = 6, period: int = 30,
                          algorithm: str = "sha1") -> str:
    """URI otpauth:// để vẽ mã QR đăng ký ứng dụng xác thực.

    Nhãn có dạng ``Issuer:tài khoản``; khóa được chuẩn hóa lại thành
    base32 chữ hoa không đệm trước khi gắn vào URI.
    """
    name = _check_totp_params(digits, period, algorithm)
    account = str(account_name or "").strip()
    issuer_name = str(issuer or "").strip()
    if not account or not issuer_name:
        raise MfaSsoError("URI đăng ký TOTP cần tên tài khoản và issuer")
    normalized = base64.b32encode(
        normalize_totp_secret(secret)).decode("ascii").rstrip("=")
    label = quote(f"{issuer_name}:{account}", safe="")
    query = urlencode({
        "secret": normalized,
        "issuer": issuer_name,
        "algorithm": name.upper(),
        "digits": digits,
        "period": period,
    })
    return f"otpauth://totp/{label}?{query}"


# --- OIDC: cấu hình nhà cung cấp danh tính ---

_DEFAULT_SCOPES = ("openid", "profile", "email")
_DEFAULT_USERNAME_CLAIMS = ("preferred_username", "email", "sub")
_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


@dataclass(frozen=True)
class OidcConfig:
    """Cấu hình một nhà cung cấp OIDC; client_secret không hiện khi in."""

    issuer: str
    client_id: str
    redirect_uri: str
    client_secret: str = field(default="", repr=False)
    authorization_endpoint: str = ""
    token_endpoint: str = ""
    userinfo_endpoint: str = ""
    jwks_uri: str = ""
    scopes: tuple[str, ...] = _DEFAULT_SCOPES
    username_claims: tuple[str, ...] = _DEFAULT_USERNAME_CLAIMS

    @property
    def discovery_url(self) -> str:
        return f"{self.issuer}/.well-known/openid-configuration"

    @property
    def resolved_authorization_endpoint(self) -> str:
        return self.authorization_endpoint or f"{self.issuer}/authorize"

    @property
    def resolved_token_endpoint(self) -> str:
        return self.token_endpoint or f"{self.issuer}/token"

    @property
    def resolved_userinfo_endpoint(self) -> str:
        return self.userinfo_endpoint or f"{self.issuer}/userinfo"

    @property
    def resolved_jwks_uri(self) -> str:
        return self.jwks_uri or f"{self.issuer}/.well-known/jwks.json"


def _check_url(value: str, label: str, *, allow_query: bool = False) -> str:
    """URL phải https; http chỉ cho máy local khi phát triển/kiểm thử."""
    text = str(value or "").strip()
    parsed = urlparse(text)
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise MfaSsoError(f"{label} phải là URL http(s) đầy đủ")
    if parsed.scheme == "http" and parsed.hostname not in _LOCAL_HOSTS:
        raise MfaSsoError(f"{label} ngoài máy local bắt buộc dùng https")
    if parsed.fragment or (parsed.query and not allow_query):
        raise MfaSsoError(f"{label} không được chứa query/fragment")
    if parsed.username or parsed.password:
        raise MfaSsoError(f"{label} không được chứa tên/mật khẩu trong URL")
    return text.rstrip("/")


def _split_list(raw: str, default: tuple[str, ...]) -> tuple[str, ...]:
    items = tuple(part for part in re.split(r"[\s,]+", str(raw or "")) if part)
    return items or default


def _make_config(*, issuer: str, client_id: str, client_secret: str,
                 redirect_uri: str, authorization_endpoint: str = "",
                 token_endpoint: str = "", userinfo_endpoint: str = "",
                 jwks_uri: str = "",
                 scopes: tuple[str, ...] = _DEFAULT_SCOPES,
                 username_claims: tuple[str, ...] = _DEFAULT_USERNAME_CLAIMS
                 ) -> OidcConfig:
    if not str(client_id or "").strip():
        raise MfaSsoError("OIDC client_id không được trống")
    scope_tuple = tuple(dict.fromkeys(scopes)) or _DEFAULT_SCOPES
    if "openid" not in scope_tuple:
        scope_tuple = ("openid",) + scope_tuple
    return OidcConfig(
        issuer=_check_url(issuer, "OIDC issuer"),
        client_id=str(client_id).strip(),
        client_secret=str(client_secret or ""),
        redirect_uri=_check_url(redirect_uri, "OIDC redirect_uri"),
        authorization_endpoint=(_check_url(
            authorization_endpoint, "OIDC authorization_endpoint",
            allow_query=True) if authorization_endpoint else ""),
        token_endpoint=(_check_url(token_endpoint, "OIDC token_endpoint")
                        if token_endpoint else ""),
        userinfo_endpoint=(_check_url(userinfo_endpoint,
                                      "OIDC userinfo_endpoint")
                           if userinfo_endpoint else ""),
        jwks_uri=_check_url(jwks_uri, "OIDC jwks_uri") if jwks_uri else "",
        scopes=scope_tuple,
        username_claims=tuple(username_claims) or _DEFAULT_USERNAME_CLAIMS,
    )


def load_oidc_config(env: dict | None = None) -> OidcConfig | None:
    """Nạp cấu hình OIDC từ biến môi trường (hoặc dict truyền vào để test).

    Trả None khi SSO chưa bật (thiếu cả OIDC_ISSUER, OIDC_CLIENT_ID,
    OIDC_REDIRECT_URI). Đặt dở dang một phần thì MfaSsoError nêu tên
    biến còn thiếu, không nêu giá trị.
    """
    source = os.environ if env is None else env
    values = {name: str(source.get(name, "") or "").strip() for name in (
        "OIDC_ISSUER", "OIDC_CLIENT_ID", "OIDC_REDIRECT_URI")}
    if not any(values.values()):
        return None
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise MfaSsoError(
            "Cấu hình OIDC đặt dở dang, còn thiếu: " + ", ".join(missing))
    return _make_config(
        issuer=values["OIDC_ISSUER"],
        client_id=values["OIDC_CLIENT_ID"],
        client_secret=str(source.get("OIDC_CLIENT_SECRET", "") or ""),
        redirect_uri=values["OIDC_REDIRECT_URI"],
        authorization_endpoint=str(
            source.get("OIDC_AUTHORIZATION_ENDPOINT", "") or "").strip(),
        token_endpoint=str(source.get("OIDC_TOKEN_ENDPOINT", "") or "").strip(),
        userinfo_endpoint=str(
            source.get("OIDC_USERINFO_ENDPOINT", "") or "").strip(),
        jwks_uri=str(source.get("OIDC_JWKS_URI", "") or "").strip(),
        scopes=_split_list(str(source.get("OIDC_SCOPES", "") or ""),
                           _DEFAULT_SCOPES),
        username_claims=_split_list(
            str(source.get("OIDC_USERNAME_CLAIMS", "") or ""),
            _DEFAULT_USERNAME_CLAIMS),
    )


def oidc_config_from_discovery(discovery: dict, *, client_id: str,
                               redirect_uri: str, client_secret: str = "",
                               expected_issuer: str | None = None,
                               scopes: tuple[str, ...] = _DEFAULT_SCOPES,
                               username_claims: tuple[str, ...] =
                               _DEFAULT_USERNAME_CLAIMS) -> OidcConfig:
    """Dựng cấu hình từ tài liệu discovery IdP đã tải (hàm thuần, không mạng).

    Tầng tích hợp tự tải ``<issuer>/.well-known/openid-configuration``
    rồi truyền JSON vào đây. Issuer trong tài liệu phải khớp
    ``expected_issuer`` nếu có, tránh dùng nhầm tài liệu của IdP khác.
    """
    if not isinstance(discovery, dict):
        raise MfaSsoError("Tài liệu discovery OIDC phải là object JSON")
    issuer = str(discovery.get("issuer") or "").strip()
    if not issuer:
        raise MfaSsoError("Tài liệu discovery OIDC thiếu issuer")
    if expected_issuer and issuer.rstrip("/") != expected_issuer.rstrip("/"):
        raise MfaSsoError("Issuer trong discovery không khớp cấu hình")
    endpoints = {}
    for key in ("authorization_endpoint", "token_endpoint",
                "userinfo_endpoint", "jwks_uri"):
        endpoints[key] = str(discovery.get(key) or "").strip()
    if not endpoints["authorization_endpoint"] or not endpoints["token_endpoint"]:
        raise MfaSsoError(
            "Tài liệu discovery OIDC thiếu authorization/token endpoint")
    return _make_config(
        issuer=issuer, client_id=client_id, client_secret=client_secret,
        redirect_uri=redirect_uri, scopes=scopes,
        username_claims=username_claims, **endpoints)


# --- OIDC state ký HMAC + PKCE + URL ủy quyền ---

@dataclass(frozen=True)
class OidcState:
    """Nội dung state đã kiểm chữ ký: nonce, trang quay về, hết hạn."""

    nonce: str
    return_to: str
    issued_at: int
    expires_at: int


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _check_signing_secret(signing_secret: str) -> bytes:
    secret = str(signing_secret or "")
    if len(secret) < 16:
        raise MfaSsoError("Bí mật ký state OIDC phải dài ít nhất 16 ký tự")
    return secret.encode("utf-8")


def _check_return_to(return_to: str) -> str:
    """Trang quay về sau đăng nhập chỉ nhận đường dẫn nội bộ.

    Chặn URL tuyệt đối và dạng //ten-mien để state không biến thành
    lỗ chuyển hướng mở (open redirect) sang trang giả mạo.
    """
    target = str(return_to or "/").strip() or "/"
    parsed = urlparse(target)
    if (not target.startswith("/") or target.startswith("//")
            or parsed.scheme or parsed.netloc or "\\" in target
            or any(ord(ch) < 32 for ch in target)):
        raise MfaSsoError("Trang quay về sau đăng nhập phải là đường dẫn nội bộ")
    return target


def create_oidc_state(signing_secret: str, *, ttl_seconds: int = 600,
                      now: int | None = None, nonce: str | None = None,
                      return_to: str = "/") -> tuple[str, str]:
    """Sinh state ký HMAC-SHA256; trả (state, nonce).

    State mang nonce ngẫu nhiên, thời điểm phát hành/hết hạn và trang
    quay về nội bộ. Tầng tích hợp gửi state + nonce trong URL ủy
    quyền, khi IdP quay về phải gọi verify_oidc_state và đối chiếu
    nonce trong ID token với nonce ở đây.
    """
    key = _check_signing_secret(signing_secret)
    if ttl_seconds <= 0 or ttl_seconds > 3600:
        raise MfaSsoError("Thời hạn state OIDC phải từ 1 đến 3600 giây")
    issued = int(time.time()) if now is None else int(now)
    nonce_value = str(nonce or "").strip() or secrets.token_urlsafe(24)
    payload = {
        "v": 1, "nonce": nonce_value, "return_to": _check_return_to(return_to),
        "iat": issued, "exp": issued + int(ttl_seconds),
        "jti": secrets.token_hex(8),
    }
    body = _b64url_encode(json.dumps(payload, separators=(",", ":"),
                                     ensure_ascii=False).encode("utf-8"))
    signature = hmac.new(key, body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{_b64url_encode(signature)}", nonce_value


def verify_oidc_state(state: str, signing_secret: str, *,
                      now: int | None = None) -> OidcState:
    """Kiểm chữ ký + hết hạn của state; sai/hết hạn thì MfaSsoError."""
    key = _check_signing_secret(signing_secret)
    parts = str(state or "").split(".")
    if len(parts) != 2 or not all(parts):
        raise MfaSsoError("State OIDC không hợp lệ")
    expected = hmac.new(key, parts[0].encode("ascii"), hashlib.sha256).digest()
    try:
        signature = _b64url_decode(parts[1])
        payload = json.loads(_b64url_decode(parts[0]))
    except (ValueError, TypeError) as exc:
        raise MfaSsoError("State OIDC không hợp lệ") from exc
    if not hmac.compare_digest(signature, expected):
        raise MfaSsoError("State OIDC không hợp lệ")
    if not isinstance(payload, dict) or payload.get("v") != 1:
        raise MfaSsoError("State OIDC không hợp lệ")
    current = int(time.time()) if now is None else int(now)
    expires = int(payload.get("exp") or 0)
    if expires <= current:
        raise MfaSsoError("State OIDC đã hết hạn; bắt đầu lại đăng nhập")
    nonce = str(payload.get("nonce") or "")
    if not nonce:
        raise MfaSsoError("State OIDC không hợp lệ")
    return OidcState(nonce=nonce,
                     return_to=_check_return_to(
                         str(payload.get("return_to") or "/")),
                     issued_at=int(payload.get("iat") or 0),
                     expires_at=expires)


def code_challenge_s256(code_verifier: str) -> str:
    """Thử thách PKCE S256 từ code_verifier (RFC 7636)."""
    verifier = str(code_verifier or "")
    if not 43 <= len(verifier) <= 128 or not re.fullmatch(
            r"[A-Za-z0-9\-._~]+", verifier):
        raise MfaSsoError("code_verifier PKCE phải dài 43-128 ký tự an toàn URL")
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return _b64url_encode(digest)


def generate_pkce_pair() -> tuple[str, str]:
    """Sinh (code_verifier, code_challenge) cho một luồng đăng nhập.

    Verifier giữ phía máy chủ (gắn với state/phiên chờ), chỉ
    challenge đi trong URL ủy quyền; khi đổi code lấy token mới
    trình verifier để IdP đối chiếu.
    """
    verifier = secrets.token_urlsafe(48)
    return verifier, code_challenge_s256(verifier)


def build_authorization_url(config: OidcConfig, *, state: str, nonce: str,
                            code_challenge: str | None = None) -> str:
    """URL chuyển người dùng sang IdP đăng nhập (response_type=code).

    Luôn kèm state chống CSRF và nonce chống phát lại ID token; có
    code_challenge thì kèm PKCE S256. Endpoint đã có query sẵn vẫn
    nối đúng dấu ? hoặc &.
    """
    if not isinstance(config, OidcConfig):
        raise MfaSsoError("Thiếu cấu hình OIDC")
    if not str(state or "").strip() or not str(nonce or "").strip():
        raise MfaSsoError("URL ủy quyền OIDC bắt buộc có state và nonce")
    params = {
        "response_type": "code",
        "client_id": config.client_id,
        "redirect_uri": config.redirect_uri,
        "scope": " ".join(config.scopes),
        "state": state,
        "nonce": nonce,
    }
    if code_challenge:
        params["code_challenge"] = str(code_challenge)
        params["code_challenge_method"] = "S256"
    endpoint = config.resolved_authorization_endpoint
    separator = "&" if parse_qsl(urlparse(endpoint).query) else "?"
    return f"{endpoint}{separator}{urlencode(params)}"


# --- Ánh xạ claims đã kiểm chứng sang tên đăng nhập nội bộ ---

_USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def _username_candidates(raw: str) -> list[str]:
    """Các dạng tên ứng viên từ một claim: nguyên dạng và dạng gạch ngang.

    Ví dụ "PM.Alpha@cong-ty.example" cho ứng viên "pm.alpha" và
    "pm-alpha" để khớp tài khoản nội bộ đặt tên bằng gạch ngang.
    """
    text = str(raw or "").strip().lower()
    if "@" in text:
        text = text.split("@", 1)[0]
    text = re.sub(r"\s+", "-", text)
    candidates = []
    for candidate in (text, re.sub(r"[._]+", "-", text)):
        if _USERNAME_RE.match(candidate) and candidate not in candidates:
            candidates.append(candidate)
    return candidates


def username_from_claims(claims: dict, *,
                         allowed_usernames=None,
                         username_claims: tuple[str, ...] =
                         _DEFAULT_USERNAME_CLAIMS) -> str | None:
    """Ánh xạ claims OIDC đã kiểm chứng sang tên đăng nhập nội bộ.

    Thử lần lượt các claim trong ``username_claims`` (mặc định
    preferred_username, rồi email, rồi sub). Claim email chỉ dùng
    khi ``email_verified`` là true — email chưa xác minh thì người
    khác có thể khai trùng email của nạn nhân. Có
    ``allowed_usernames`` thì chỉ trả tên khớp một tài khoản đã có
    (giữ đúng cách viết của tài khoản đó), không khớp thì None:
    không tự tạo tài khoản, không tự cấp quyền. Không truyền danh
    sách thì trả tên đã chuẩn hóa đầu tiên hợp lệ. Claims rỗng/sai
    khuôn trả None.
    """
    if not isinstance(claims, dict):
        return None
    allowed: dict[str, str] | None = None
    if allowed_usernames is not None:
        allowed = {str(name).strip().lower(): str(name)
                   for name in allowed_usernames if str(name).strip()}
    for claim_name in username_claims:
        raw = claims.get(claim_name)
        if not isinstance(raw, str) or not raw.strip():
            continue
        if claim_name == "email":
            verified = claims.get("email_verified")
            if verified is not True and str(verified).lower() != "true":
                continue
        for candidate in _username_candidates(raw):
            if allowed is None:
                return candidate
            if candidate in allowed:
                return allowed[candidate]
    return None
