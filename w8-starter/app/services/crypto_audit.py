"""Patch 12 (Tuần 8): mã hóa dữ liệu nhạy cảm + chuỗi băm nhật ký.

Module độc lập, chưa nối vào main/workflow. Ba việc, ép bằng code:

1. Mã hóa văn bản bằng AES-256-GCM (thư viện ``cryptography``):
   mỗi lần mã hóa dùng nonce ngẫu nhiên 12 byte riêng, bản mã có thẻ
   xác thực nên sửa một ký tự là giải mã thất bại, không trả dữ kiện sai.
   Python chuẩn (stdlib) không có AES, tự viết AES là không an toàn nên
   phần này cần thêm dependency ``cryptography`` (xem báo cáo Patch 12).
   Thiếu thư viện thì hàm mã hóa báo lỗi rõ ràng, phần chuỗi băm ở dưới
   chỉ dùng stdlib nên vẫn chạy được.
2. Chuỗi băm (hash-chain) cho nhật ký kiểm toán: mỗi dòng nhật ký chứa
   băm SHA-256 của chính nó kèm băm của dòng trước, sửa/xóa/đổi thứ tự
   một dòng ở giữa là kiểm chứng phát hiện được.
3. Xoay khóa (secret rotation): sinh khóa mới, giải mã bằng khóa cũ
   trong giai đoạn chuyển tiếp, mã hóa lại sang khóa mới.

Khóa mã hóa lấy từ biến môi trường ``DATA_ENCRYPTION_KEY``: chuỗi
base64 của đúng 32 byte ngẫu nhiên (AES-256). Sinh khóa bằng
``generate_encryption_key()`` rồi đặt vào môi trường của máy chủ,
không ghi khóa vào code, git hay log. Mọi thông báo lỗi trong module
này không bao giờ chứa giá trị khóa hay văn bản gốc.

Định dạng bản mã lưu trữ (một chuỗi, lưu được vào cột TEXT)::

    enc:v1:<key_id>:<base64url(nonce 12 byte + bản mã + thẻ 16 byte)>

``key_id`` là 16 ký tự hex đầu của SHA-256(khóa): đủ để biết bản mã
đang dùng khóa nào khi xoay khóa, nhưng không suy ngược ra khóa.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import unicodedata
from collections.abc import Iterable, Mapping, Sequence

ENCRYPTION_KEY_ENV = "DATA_ENCRYPTION_KEY"
PREVIOUS_KEY_ENV = "DATA_ENCRYPTION_KEY_PREVIOUS"
KEY_BYTES = 32          # AES-256
NONCE_BYTES = 12        # nonce chuẩn khuyến nghị cho AES-GCM
TOKEN_PREFIX = "enc:v1:"
_DEFAULT_AAD = b"ai-delivery-assistant:report-field:v1"
GENESIS_HASH = "0" * 64  # băm "dòng trước" của dòng nhật ký đầu tiên
_HASH_FIELDS = ("entry_hash", "prev_hash", "hash")


class CryptoAuditError(Exception):
    """Lỗi chung của module mã hóa/chuỗi băm."""


class CryptoConfigError(CryptoAuditError):
    """Khóa cấu hình sai/thiếu (thông báo không chứa giá trị khóa)."""


class CryptoDependencyError(CryptoAuditError):
    """Chưa cài thư viện cryptography nên chưa mã hóa được."""


class DecryptionError(CryptoAuditError):
    """Bản mã hỏng, bị sửa, sai khóa hoặc sai ngữ cảnh gắn kèm."""


# ---------------------------------------------------------------- khóa

def generate_encryption_key() -> str:
    """Sinh khóa AES-256 mới dạng base64 để đặt vào biến môi trường.

    Chỉ in/hiển thị một lần cho người vận hành chép vào cấu hình máy
    chủ; không ghi vào code, git, log hay báo cáo.
    """
    return base64.b64encode(os.urandom(KEY_BYTES)).decode("ascii")


def parse_encryption_key(value: str | bytes) -> bytes:
    """Đọc khóa từ chuỗi base64 (hoặc bytes thô) và kiểm đúng 32 byte.

    Chấp nhận base64 thường và base64url, có/không dấu đệm ``=`` ở cuối
    (một số bảng điều khiển cắt mất dấu đệm khi chép). Sai định dạng
    hoặc sai độ dài đều báo lỗi, không kèm giá trị khóa trong thông báo.
    """
    if isinstance(value, bytes):
        raw = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise CryptoConfigError("khóa mã hóa trống")
        padded = text + "=" * (-len(text) % 4)
        try:
            raw = base64.b64decode(padded, altchars=b"-_", validate=False)
        except (binascii.Error, ValueError):
            raise CryptoConfigError(
                "khóa mã hóa không phải chuỗi base64 hợp lệ") from None
        # b64decode bỏ qua ký tự lạ khi validate=False; kiểm lại bằng
        # cách mã hóa ngược để chuỗi rác không lọt thành khóa ngắn.
        canonical = base64.b64encode(raw).decode("ascii").rstrip("=")
        given = text.rstrip("=").replace("-", "+").replace("_", "/")
        if not hmac.compare_digest(canonical, given):
            raise CryptoConfigError(
                "khóa mã hóa không phải chuỗi base64 hợp lệ")
    else:
        raise CryptoConfigError("khóa mã hóa phải là chuỗi base64 hoặc bytes")
    if len(raw) != KEY_BYTES:
        raise CryptoConfigError(
            f"khóa mã hóa phải đúng {KEY_BYTES} byte sau khi giải base64, "
            f"đang nhận {len(raw)} byte")
    return raw


def load_encryption_key(env_name: str = ENCRYPTION_KEY_ENV,
                        environ: Mapping[str, str] | None = None) -> bytes:
    """Lấy khóa từ biến môi trường; thiếu/sai thì báo lỗi rõ tên biến."""
    source = os.environ if environ is None else environ
    value = source.get(env_name, "")
    if not value.strip():
        raise CryptoConfigError(
            f"chưa đặt biến môi trường {env_name} "
            f"(base64 của {KEY_BYTES} byte ngẫu nhiên)")
    try:
        return parse_encryption_key(value)
    except CryptoConfigError as exc:
        raise CryptoConfigError(f"{env_name}: {exc}") from None


def key_id(key: str | bytes) -> str:
    """Mã nhận diện khóa (16 hex đầu của SHA-256 khóa), không lộ khóa."""
    return hashlib.sha256(parse_encryption_key(key)).hexdigest()[:16]


def _resolve_key(key: str | bytes | None) -> bytes:
    return load_encryption_key() if key is None else parse_encryption_key(key)


def _aad_bytes(associated_data: str | bytes | None) -> bytes:
    """Dữ kiện gắn kèm xác thực (AAD): không mã hóa nhưng chống tráo đổi.

    Gắn bản mã với ngữ cảnh của nó (vd ``ALPHA:rpt-123:draft``) thì chép
    bản mã sang báo cáo/project khác sẽ giải mã thất bại. Không truyền
    thì dùng ngữ cảnh mặc định của hệ thống.
    """
    if associated_data is None:
        return _DEFAULT_AAD
    if isinstance(associated_data, str):
        return associated_data.encode("utf-8")
    return bytes(associated_data)


def _aesgcm(key: bytes):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        raise CryptoDependencyError(
            "chưa cài thư viện cryptography; thêm "
            "'cryptography>=42,<52' vào requirements rồi cài lại"
        ) from None
    return AESGCM(key)


# ------------------------------------------------------------ mã hóa text

def encrypt_text(plaintext: str, key: str | bytes | None = None, *,
                 associated_data: str | bytes | None = None) -> str:
    """Mã hóa một chuỗi văn bản thành token ``enc:v1:...`` lưu trữ được.

    ``key=None`` nghĩa là lấy khóa từ ``DATA_ENCRYPTION_KEY``. Hai lần
    mã hóa cùng một văn bản cho hai token khác nhau (nonce ngẫu nhiên),
    nên nhìn token không đoán được hai bản gốc có giống nhau không.
    """
    if not isinstance(plaintext, str):
        raise TypeError("encrypt_text chỉ nhận văn bản str")
    raw_key = _resolve_key(key)
    nonce = os.urandom(NONCE_BYTES)
    sealed = _aesgcm(raw_key).encrypt(
        nonce, plaintext.encode("utf-8"), _aad_bytes(associated_data))
    body = base64.urlsafe_b64encode(nonce + sealed).decode("ascii")
    return f"{TOKEN_PREFIX}{key_id(raw_key)}:{body}"


def is_encrypted_text(value: object) -> bool:
    """Kiểm nhanh một giá trị có đúng dáng token mã hóa của module không."""
    if not isinstance(value, str) or not value.startswith(TOKEN_PREFIX):
        return False
    parts = value[len(TOKEN_PREFIX):].split(":", 1)
    return len(parts) == 2 and len(parts[0]) == 16 and bool(parts[1])


def _split_token(token: str) -> tuple[str, bytes]:
    if not is_encrypted_text(token):
        raise DecryptionError("bản mã không đúng định dạng enc:v1:<key_id>:<dữ liệu>")
    kid, body = token[len(TOKEN_PREFIX):].split(":", 1)
    try:
        raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
    except (binascii.Error, ValueError):
        raise DecryptionError("phần dữ liệu của bản mã không phải base64 hợp lệ") from None
    if len(raw) <= NONCE_BYTES:
        raise DecryptionError("bản mã quá ngắn, thiếu nonce hoặc thẻ xác thực")
    return kid, raw


def token_key_id(token: str) -> str:
    """key_id ghi trong token, để biết bản mã đang dùng khóa nào."""
    return _split_token(token)[0]


def decrypt_text(token: str, key: str | bytes | None = None, *,
                 associated_data: str | bytes | None = None,
                 previous_keys: Iterable[str | bytes] = ()) -> str:
    """Giải mã token về văn bản gốc.

    Thử khóa chính trước, rồi tới từng khóa trong ``previous_keys``
    (giai đoạn xoay khóa: dữ liệu cũ chưa mã hóa lại vẫn đọc được).
    Nếu không truyền khóa nào, lấy khóa chính từ
    ``DATA_ENCRYPTION_KEY`` và khóa cũ từ
    ``DATA_ENCRYPTION_KEY_PREVIOUS`` nếu biến đó có đặt. Sai khóa, bản
    mã bị sửa một ký tự, hoặc sai ``associated_data`` đều raise
    ``DecryptionError`` — không bao giờ trả văn bản sai một phần.
    """
    kid, raw = _split_token(token)
    nonce, sealed = raw[:NONCE_BYTES], raw[NONCE_BYTES:]
    aad = _aad_bytes(associated_data)

    candidates: list[bytes] = [_resolve_key(key)]
    candidates.extend(parse_encryption_key(k) for k in previous_keys)
    if key is None and not candidates[1:] and os.getenv(PREVIOUS_KEY_ENV, "").strip():
        candidates.append(load_encryption_key(PREVIOUS_KEY_ENV))

    # Khóa khớp key_id trong token thử trước; vẫn thử các khóa còn lại
    # để token cũ (trước khi có key_id chuẩn) không bị kẹt.
    candidates.sort(key=lambda k: key_id(k) != kid)
    for raw_key in candidates:
        try:
            plain = _aesgcm(raw_key).decrypt(nonce, sealed, aad)
        except CryptoDependencyError:
            raise
        except Exception:
            continue  # sai khóa/thẻ xác thực: thử khóa kế tiếp
        try:
            return plain.decode("utf-8")
        except UnicodeDecodeError:
            raise DecryptionError("văn bản giải mã không phải UTF-8 hợp lệ") from None
    raise DecryptionError(
        "không giải mã được: sai khóa, bản mã đã bị sửa, "
        "hoặc sai ngữ cảnh gắn kèm (associated_data)")


# ------------------------------------------------------------ xoay khóa

def rotate_ciphertext(token: str, *, old_key: str | bytes,
                      new_key: str | bytes,
                      associated_data: str | bytes | None = None) -> str:
    """Mã hóa lại một token từ khóa cũ sang khóa mới.

    Đã ở khóa mới rồi thì kiểm chứng giải mã được rồi trả nguyên token
    (chạy lại nhiều lần không hại — tính lũy đẳng, tiện cho script xoay
    khóa chạy dở rồi chạy tiếp). Token hỏng/sai khóa cũ thì raise,
    không lặng lẽ bỏ qua để dữ liệu mất dấu.
    """
    new_raw = parse_encryption_key(new_key)
    if token_key_id(token) == key_id(new_raw):
        decrypt_text(token, new_raw, associated_data=associated_data)
        return token
    plaintext = decrypt_text(token, old_key, associated_data=associated_data)
    return encrypt_text(plaintext, new_raw, associated_data=associated_data)


def rotate_ciphertexts(tokens: Iterable[str], *, old_key: str | bytes,
                       new_key: str | bytes,
                       associated_data: str | bytes | None = None) -> list[str]:
    """Xoay khóa cả lô token; một token lỗi là dừng, không trả nửa vời.

    Người gọi chỉ ghi đè dữ liệu khi cả lô xoay xong, tránh trạng thái
    nửa cũ nửa mới mà không biết dòng nào đã xoay.
    """
    return [rotate_ciphertext(t, old_key=old_key, new_key=new_key,
                              associated_data=associated_data)
            for t in tokens]


# ------------------------------------------------- chuỗi băm nhật ký

def _canonical_json(value: object) -> str:
    """JSON chuẩn hóa để băm: khóa sắp xếp, không khoảng trắng thừa.

    Cùng một nội dung dù thứ tự khóa trong dict khác nhau vẫn cho cùng
    một chuỗi băm. Chuỗi được chuẩn hóa Unicode NFC trước khi băm để
    tiếng Việt gõ từ hai hệ điều hành khác nhau không lệch băm oan.
    Giá trị không serialize được (set, object lạ...) raise TypeError —
    nhật ký chỉ nên chứa str/int/float/bool/None/list/dict.
    """
    def normalize(item: object) -> object:
        if isinstance(item, str):
            return unicodedata.normalize("NFC", item)
        if isinstance(item, Mapping):
            return {str(k): normalize(v) for k, v in item.items()}
        if isinstance(item, (list, tuple)):
            return [normalize(v) for v in item]
        return item

    try:
        return json.dumps(normalize(value), ensure_ascii=False,
                          sort_keys=True, separators=(",", ":"),
                          allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise TypeError(
            "dòng nhật ký chứa giá trị không băm ổn định được "
            f"(chỉ dùng str/int/float/bool/None/list/dict): {exc}") from None


def compute_entry_hash(entry: Mapping[str, object],
                       prev_hash: str = GENESIS_HASH) -> str:
    """Băm SHA-256 của một dòng nhật ký gắn với băm dòng trước.

    Các trường băm (``entry_hash``/``prev_hash``/``hash``) trong
    ``entry`` bị bỏ qua khi tính, nên truyền nguyên dòng đã lưu vào
    vẫn tính lại đúng. ``prev_hash`` phải là 64 ký tự hex.
    """
    if not (isinstance(prev_hash, str) and len(prev_hash) == 64
            and all(c in "0123456789abcdef" for c in prev_hash.lower())):
        raise ValueError("prev_hash phải là chuỗi hex 64 ký tự")
    content = {k: v for k, v in entry.items() if k not in _HASH_FIELDS}
    payload = _canonical_json({"prev_hash": prev_hash.lower(),
                               "entry": content})
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def chain_audit_entries(
        entries: Iterable[Mapping[str, object]],
        start_prev_hash: str = GENESIS_HASH) -> list[dict]:
    """Gắn ``prev_hash``/``entry_hash`` cho một dãy dòng nhật ký.

    Trả danh sách dict mới, không sửa dữ liệu gốc. ``start_prev_hash``
    dùng khi nối tiếp một chuỗi đã có (lấy ``audit_head_hash`` của
    phần trước) thay vì bắt đầu từ đầu.
    """
    chained: list[dict] = []
    prev = start_prev_hash
    for entry in entries:
        current = {k: v for k, v in entry.items() if k not in _HASH_FIELDS}
        current["prev_hash"] = prev
        current["entry_hash"] = compute_entry_hash(current, prev)
        chained.append(current)
        prev = current["entry_hash"]
    return chained


def append_audit_entry(chain: list[dict],
                       entry: Mapping[str, object]) -> dict:
    """Thêm một dòng vào cuối chuỗi tại chỗ và trả dòng đã gắn băm."""
    prev = audit_head_hash(chain)
    chained = chain_audit_entries([entry], start_prev_hash=prev)[0]
    chain.append(chained)
    return chained


def audit_head_hash(entries: Sequence[Mapping[str, object]]) -> str:
    """Băm của dòng cuối (điểm neo của chuỗi); chuỗi rỗng = genesis."""
    if not entries:
        return GENESIS_HASH
    head = entries[-1].get("entry_hash")
    return head if isinstance(head, str) and head else GENESIS_HASH


def verify_audit_chain_detailed(
        entries: Sequence[Mapping[str, object]], *,
        start_prev_hash: str = GENESIS_HASH,
        expected_head_hash: str | None = None) -> dict:
    """Kiểm chứng chuỗi băm, trả chi tiết để hiển thị/lưu bằng chứng.

    Trả ``{ok, checked, head_hash, first_bad_index, reason}``.
    ``expected_head_hash`` là điểm neo lưu ở nơi khác (vd bản ghi
    triển khai, báo cáo tuần đã gửi): chuỗi băm tự nó phát hiện sửa/
    xóa/đổi thứ tự dòng ở giữa, nhưng cắt cụt mấy dòng cuối hoặc viết
    lại toàn bộ chuỗi thì chỉ lộ khi so với điểm neo bên ngoài.
    """
    prev = start_prev_hash
    for index, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            return {"ok": False, "checked": index,
                    "head_hash": audit_head_hash(entries),
                    "first_bad_index": index,
                    "reason": f"dòng {index} không phải object nhật ký"}
        stored_prev = entry.get("prev_hash")
        stored_hash = entry.get("entry_hash")
        if stored_prev != prev:
            return {"ok": False, "checked": index,
                    "head_hash": audit_head_hash(entries),
                    "first_bad_index": index,
                    "reason": f"dòng {index}: prev_hash không khớp băm dòng trước "
                              "(dòng trước bị sửa/xóa hoặc thứ tự bị đổi)"}
        if not isinstance(stored_hash, str) or not hmac.compare_digest(
                stored_hash, compute_entry_hash(entry, prev)):
            return {"ok": False, "checked": index,
                    "head_hash": audit_head_hash(entries),
                    "first_bad_index": index,
                    "reason": f"dòng {index}: entry_hash không khớp nội dung "
                              "(nội dung dòng đã bị sửa sau khi ghi)"}
        prev = stored_hash
    head = prev if entries else start_prev_hash
    if expected_head_hash is not None and not hmac.compare_digest(
            head, expected_head_hash):
        return {"ok": False, "checked": len(entries), "head_hash": head,
                "first_bad_index": None,
                "reason": "băm đầu chuỗi không khớp điểm neo đã lưu "
                          "(chuỗi bị cắt cụt, thêm dòng, hoặc viết lại)"}
    return {"ok": True, "checked": len(entries), "head_hash": head,
            "first_bad_index": None,
            "reason": f"chuỗi nguyên vẹn {len(entries)} dòng"}


def verify_audit_chain(entries: Sequence[Mapping[str, object]], *,
                       start_prev_hash: str = GENESIS_HASH,
                       expected_head_hash: str | None = None) -> bool:
    """True nếu chuỗi băm nguyên vẹn (xem bản chi tiết để biết lý do)."""
    return verify_audit_chain_detailed(
        entries, start_prev_hash=start_prev_hash,
        expected_head_hash=expected_head_hash)["ok"]
