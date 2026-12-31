"""Đăng nhập Tuần 8 (Patch 02): người dùng/mật khẩu + JWT có hết hạn.

Thay mã đăng nhập tĩnh Tuần 7 (token demo không hết hạn, ai cầm mã
cũng dùng mãi) bằng phiên đăng nhập thật:

- Đăng nhập bằng tên đăng nhập + mật khẩu. Mật khẩu chỉ lưu dạng băm
  PBKDF2-HMAC-SHA256 có muối riêng từng tài khoản, không lưu chữ rõ.
- Mã truy cập là JWT ký HS256, hết hạn ngắn (mặc định 15 phút):
  header.payload.signature, máy chủ kiểm chữ ký + thời gian hết hạn
  ở mọi yêu cầu. Client không tự khai vai trò/project được.
- Mã làm mới (refresh token) dài hạn hơn (mặc định 8 giờ), xoay vòng
  sau mỗi lần dùng: dùng một lần là mã cũ mất hiệu lực. Phía máy chủ
  chỉ lưu bản băm SHA-256 của mã làm mới (bảng auth_sessions trong
  kho báo cáo), nên lộ cơ sở dữ liệu cũng không dùng lại được mã.
- Thu hồi được một phiên hoặc mọi phiên: đăng xuất có hiệu lực ngay,
  kể cả mã truy cập chưa hết hạn, vì máy chủ kiểm phiên còn sống.
- Đăng nhập sai nhiều lần bị khóa tạm thời (giới hạn tốc độ ở
  app/main.py + bảng auth_login_attempts).

Cấu hình qua biến môi trường (không commit .env):
    AUTH_USERS_JSON={"pm-alpha": {"password": "...", "role": "pm",
                                   "projects": ["ALPHA"]}, ...}
    JWT_SECRET=<chuỗi bí mật dài, riêng của môi trường>
Mỗi tài khoản nhận "password" (máy chủ băm ngay khi nạp) hoặc
"password_hash" dạng pbkdf2_sha256$số_lượt$muối_b64$băm_b64.

Tài khoản demo local ở DEMO_USERS chỉ để chạy thử trên máy học viên
và hiện rõ trên màn hình đăng nhập khi đang ở chế độ demo. Khi
AUTH_USERS_JSON đã đặt thì tài khoản demo không dùng được nữa; khi
JWT_SECRET đã đặt thì bí mật demo không dùng nữa. Môi trường
APP_ENV=staging/production bắt buộc đặt cả hai biến, thiếu là máy
chủ không khởi động thay vì lặng lẽ dùng bí mật demo.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass, field

ROLES = ("pm", "viewer", "stakeholder", "admin")
PROJECTS = ("ALPHA", "BETA", "GAMMA")

# Tài khoản demo LOCAL, công khai có chủ đích để demo lớp chạy ngay.
# Mật khẩu demo chỉ có giá trị trên máy local; staging đặt
# AUTH_USERS_JSON + JWT_SECRET là các tài khoản này mất hiệu lực.
DEMO_USERS = {
    "pm-alpha": {"password": "Demo@Alpha1", "role": "pm",
                 "projects": ["ALPHA"]},
    "pm-alpha-2": {"password": "Demo@Alpha2", "role": "pm",
                   "projects": ["ALPHA"]},
    "viewer-alpha": {"password": "Demo@Viewer1", "role": "viewer",
                     "projects": ["ALPHA"]},
    "stakeholder-alpha": {"password": "Demo@Stake1",
                          "role": "stakeholder", "projects": ["ALPHA"]},
    "pm-beta": {"password": "Demo@Beta1", "role": "pm",
                "projects": ["BETA"]},
    "pm-gamma": {"password": "Demo@Gamma1", "role": "pm",
                 "projects": ["GAMMA"]},
    "admin": {"password": "Demo@Admin1", "role": "admin",
              "projects": ["ALPHA", "BETA", "GAMMA"]},
}
DEMO_JWT_SECRET = "demo-local-jwt-secret-chi-dung-tren-may-hoc-vien"
JWT_ISSUER = "ai-delivery-assistant"
_PBKDF2_ITERATIONS = 120_000


@dataclass(frozen=True)
class Principal:
    user: str
    role: str
    projects: tuple[str, ...]
    session_id: str | None = None
    access_expires_at: int | None = None

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    def can_view(self, project_id: str) -> bool:
        return self.is_admin or project_id in self.projects

    def can_manage(self, project_id: str) -> bool:
        """Tạo/trình/duyệt/từ chối/sửa/gửi: PM hoặc quản trị, đúng project."""
        return self.role in ("pm", "admin") and self.can_view(project_id)

    def can_view_report(self, report: dict) -> bool:
        """PM/nhân viên/quản trị xem mọi trạng thái project mình;
        bên liên quan (stakeholder) chỉ xem báo cáo đã gửi."""
        if not self.can_view(str(report.get("project_id"))):
            return False
        return self.role != "stakeholder" or report.get("status") == "sent"


@dataclass(frozen=True)
class UserAccount:
    username: str
    password_hash: str
    role: str
    projects: tuple[str, ...] = field(default_factory=tuple)
    # Patch 11: MFA TOTP tùy chọn theo tài khoản; SSO map subject/email
    # từ nhà cung cấp danh tính về tài khoản nội bộ đã cấp quyền.
    mfa_secret: str = ""
    sso_subjects: tuple[str, ...] = field(default_factory=tuple)

    def principal(self) -> Principal:
        return Principal(user=self.username, role=self.role,
                         projects=self.projects)

    def public(self) -> dict:
        return {"user": self.username, "role": self.role,
                "projects": list(self.projects),
                "mfa_enabled": bool(self.mfa_secret)}


class AuthError(Exception):
    """Thiếu/sai/hết hạn mã truy cập hoặc phiên đã thu hồi (API 401)."""


# --- Mật khẩu: băm PBKDF2 có muối, kiểm hằng thời gian ---

def hash_password(password: str, *, salt: bytes | None = None,
                  iterations: int = _PBKDF2_ITERATIONS) -> str:
    salt = salt if salt is not None else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                 salt, iterations)
    return "pbkdf2_sha256${}${}${}".format(
        iterations,
        base64.b64encode(salt).decode("ascii"),
        base64.b64encode(digest).decode("ascii"))


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, iterations, salt_b64, digest_b64 = stored.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                     salt, int(iterations))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest, expected)


# Băm giả để đăng nhập tài khoản không tồn tại tốn thời gian tương
# đương tài khoản thật, tránh lộ tài khoản nào tồn tại qua thời gian.
_DUMMY_HASH = hash_password("mat-khau-gia-khong-dung", salt=b"0123456789abcdef")


def check_credentials(users: dict[str, UserAccount], username: str,
                      password: str) -> UserAccount | None:
    account = users.get(username)
    stored = account.password_hash if account else _DUMMY_HASH
    if account is not None and verify_password(password, stored):
        return account
    if account is None:
        verify_password(password, stored)
    return None


# --- Nạp tài khoản + bí mật ký từ môi trường ---

def _is_production_like() -> bool:
    """Fail-closed: Railway/public deployment không được dùng demo auth.

    Chỉ máy local không có dấu hiệu triển khai mới được dùng tài
    khoản demo. Quên APP_ENV trên Railway vẫn bị chặn khởi động nếu
    thiếu AUTH_USERS_JSON/JWT_SECRET.
    """
    if os.getenv("APP_ENV", "").strip().lower() in (
            "staging", "production", "prod"):
        return True
    return any(os.getenv(name, "").strip() for name in (
        "RAILWAY_ENVIRONMENT", "RAILWAY_PROJECT_ID",
        "RAILWAY_SERVICE_ID", "RAILWAY_PUBLIC_DOMAIN"))


def _parse_users(raw: dict, source: str) -> dict[str, UserAccount]:
    if not isinstance(raw, dict) or not raw:
        raise RuntimeError(
            f"{source} phải là object tên đăng nhập -> "
            "{password|password_hash, role, projects}")
    users: dict[str, UserAccount] = {}
    for username, info in raw.items():
        if not isinstance(info, dict):
            raise RuntimeError(f"{source}: tài khoản {username} sai khuôn")
        role = str(info.get("role", "viewer"))
        if role not in ROLES:
            raise RuntimeError(f"{source}: vai trò {role} không hợp lệ")
        projects = tuple(str(p) for p in info.get("projects") or [])
        unknown = [p for p in projects if p not in PROJECTS]
        if unknown:
            raise RuntimeError(f"{source}: project không hợp lệ {unknown}")
        if role == "admin" and not projects:
            projects = PROJECTS
        password_hash = str(info.get("password_hash") or "")
        if not password_hash:
            password = str(info.get("password") or "")
            if not password:
                raise RuntimeError(
                    f"{source}: tài khoản {username} thiếu password")
            password_hash = hash_password(password)
        mfa_secret = str(info.get("mfa_secret") or "").strip()
        subjects = info.get("sso_subjects") or []
        if isinstance(subjects, str):
            subjects = [subjects]
        users[str(username)] = UserAccount(
            username=str(username), password_hash=password_hash,
            role=role, projects=projects, mfa_secret=mfa_secret,
            sso_subjects=tuple(str(x).strip().lower() for x in subjects
                               if str(x).strip()))
    return users


def load_users(explicit: dict | None = None) -> tuple[dict[str, UserAccount], bool]:
    """Trả (bảng tài khoản, đang dùng tài khoản demo hay không).

    Ưu tiên tham số test, rồi AUTH_USERS_JSON, cuối cùng demo local.
    Staging/production thiếu AUTH_USERS_JSON là lỗi khởi động.
    """
    if explicit is not None:
        return _parse_users(explicit, "users"), False
    raw = os.getenv("AUTH_USERS_JSON", "").strip()
    if raw:
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                "AUTH_USERS_JSON trong .env không phải JSON hợp lệ") from exc
        return _parse_users(parsed, "AUTH_USERS_JSON"), False
    if _is_production_like():
        raise RuntimeError(
            "APP_ENV=staging/production bắt buộc đặt AUTH_USERS_JSON; "
            "không dùng tài khoản demo trên staging")
    return _demo_accounts(), True


_DEMO_ACCOUNTS: dict[str, UserAccount] | None = None


def _demo_accounts() -> dict[str, UserAccount]:
    """Tài khoản demo đã băm, tính một lần cho cả tiến trình."""
    global _DEMO_ACCOUNTS
    if _DEMO_ACCOUNTS is None:
        _DEMO_ACCOUNTS = _parse_users(DEMO_USERS, "DEMO_USERS")
    return dict(_DEMO_ACCOUNTS)


def load_jwt_secret(explicit: str | None = None) -> tuple[str, bool]:
    """Trả (bí mật ký JWT, đang dùng bí mật demo hay không)."""
    if explicit:
        return explicit, False
    secret = os.getenv("JWT_SECRET", "").strip()
    if secret:
        if len(secret) < 16:
            raise RuntimeError("JWT_SECRET phải dài ít nhất 16 ký tự")
        return secret, False
    if _is_production_like():
        raise RuntimeError(
            "APP_ENV=staging/production bắt buộc đặt JWT_SECRET; "
            "không dùng bí mật demo trên staging")
    return DEMO_JWT_SECRET, True


# --- JWT HS256 bằng thư viện chuẩn, không thêm dependency ---

def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def create_access_token(account: UserAccount, secret: str, *,
                        session_id: str, ttl_seconds: int,
                        now: int | None = None) -> tuple[str, int]:
    """Tạo JWT HS256; trả (token, thời điểm hết hạn epoch giây)."""
    issued = int(time.time()) if now is None else int(now)
    expires = issued + int(ttl_seconds)
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "iss": JWT_ISSUER, "sub": account.username, "role": account.role,
        "projects": list(account.projects), "sid": session_id,
        "jti": secrets.token_hex(8), "iat": issued, "exp": expires,
        "type": "access",
    }
    signing_input = ".".join((
        _b64url_encode(json.dumps(header, separators=(",", ":")).encode()),
        _b64url_encode(json.dumps(payload, separators=(",", ":")).encode()),
    ))
    signature = hmac.new(secret.encode("utf-8"),
                         signing_input.encode("ascii"),
                         hashlib.sha256).digest()
    return f"{signing_input}.{_b64url_encode(signature)}", expires


def verify_access_token(token: str, secret: str, *,
                        now: int | None = None) -> dict:
    """Kiểm chữ ký + hết hạn + loại mã; sai là AuthError."""
    parts = token.split(".")
    if len(parts) != 3:
        raise AuthError("Mã truy cập không hợp lệ")
    signing_input = f"{parts[0]}.{parts[1]}"
    expected = hmac.new(secret.encode("utf-8"),
                        signing_input.encode("ascii"),
                        hashlib.sha256).digest()
    try:
        signature = _b64url_decode(parts[2])
        header = json.loads(_b64url_decode(parts[0]))
        payload = json.loads(_b64url_decode(parts[1]))
    except (ValueError, TypeError) as exc:
        raise AuthError("Mã truy cập không hợp lệ") from exc
    if not hmac.compare_digest(signature, expected):
        raise AuthError("Mã truy cập không hợp lệ")
    if header.get("alg") != "HS256" or payload.get("type") != "access":
        raise AuthError("Mã truy cập không hợp lệ")
    if payload.get("iss") != JWT_ISSUER:
        raise AuthError("Mã truy cập không hợp lệ")
    current = int(time.time()) if now is None else int(now)
    if int(payload.get("exp") or 0) <= current:
        raise AuthError("Phiên truy cập đã hết hạn; đăng nhập hoặc làm mới mã")
    return payload


def load_previous_jwt_secret() -> str:
    """Patch 12: bí mật ký cũ chỉ để kiểm JWT trong thời gian xoay khóa."""
    secret = os.getenv("JWT_SECRET_PREVIOUS", "").strip()
    if secret and len(secret) < 16:
        raise RuntimeError("JWT_SECRET_PREVIOUS phải dài ít nhất 16 ký tự")
    return secret


def authenticate(authorization: str | None, secret: str, *,
                 previous_secret: str = "",
                 now: int | None = None) -> Principal:
    """Kiểm header Authorization: Bearer <JWT>. Sai/hết hạn -> AuthError.

    Chỉ kiểm JWT ở đây; app/main.py kiểm thêm phiên phía máy chủ còn
    sống hay đã thu hồi (đăng xuất có hiệu lực ngay).
    """
    if not authorization or not authorization.lower().startswith("bearer "):
        raise AuthError("Thiếu header Authorization: Bearer <mã truy cập>")
    token = authorization[7:].strip()
    if not token:
        raise AuthError("Mã truy cập trống")
    try:
        payload = verify_access_token(token, secret, now=now)
    except AuthError:
        if not previous_secret:
            raise
        # Xoay khóa: JWT ký bằng khóa cũ còn hạn vẫn qua trong cửa sổ
        # chuyển đổi; mã mới luôn ký bằng khóa hiện tại.
        payload = verify_access_token(token, previous_secret, now=now)
    role = str(payload.get("role", "viewer"))
    if role not in ROLES:
        role = "viewer"
    projects = tuple(str(p) for p in payload.get("projects") or [])
    return Principal(user=str(payload.get("sub", "unknown")), role=role,
                     projects=projects,
                     session_id=str(payload.get("sid") or "") or None,
                     access_expires_at=int(payload.get("exp") or 0) or None)


# --- Mã làm mới: chữ rõ chỉ đi qua mạng một lần, máy chủ lưu băm ---

def new_refresh_token() -> str:
    return secrets.token_urlsafe(32)


def hash_refresh_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
