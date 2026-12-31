"""Test Patch 12: mã hóa AES-GCM, chuỗi băm nhật ký, xoay khóa.

Module độc lập app/services/crypto_audit.py, chưa nối vào main/workflow.
Phần AES-GCM cần thư viện cryptography: máy chưa cài thì các test đó
bị bỏ qua có ghi lý do, phần chuỗi băm/khóa (stdlib) vẫn chạy đủ.
"""
import base64
import copy
import sys

import pytest

from app.services import crypto_audit as ca

try:
    import cryptography  # noqa: F401
    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False

needs_crypto = pytest.mark.skipif(
    not HAS_CRYPTO,
    reason="chưa cài cryptography (dependency Patch 12 cần thêm)")

KEY_A = base64.b64encode(bytes(range(32))).decode("ascii")
KEY_B = base64.b64encode(bytes(range(32, 64))).decode("ascii")
SECRET_TEXT = "Báo cáo ALPHA: xíu mại chén, hạn UAT 20/11/2026, người duyệt pm-alpha-2"


def sample_entries():
    return [
        {"report_id": "rpt-1", "action": "created", "actor": "pm-alpha",
         "project_id": "ALPHA", "at": "2026-11-20T09:00:00+00:00",
         "result": "success", "request_id": "req-1"},
        {"report_id": "rpt-1", "action": "submitted", "actor": "pm-alpha",
         "project_id": "ALPHA", "at": "2026-11-20T09:05:00+00:00",
         "result": "success", "request_id": "req-2"},
        {"report_id": "rpt-1", "action": "approved", "actor": "pm-alpha-2",
         "project_id": "ALPHA", "at": "2026-11-20T10:00:00+00:00",
         "result": "success", "request_id": "req-3"},
        {"report_id": "rpt-1", "action": "sent", "actor": "pm-alpha",
         "project_id": "ALPHA", "at": "2026-11-20T10:01:00+00:00",
         "result": "success", "request_id": "req-4"},
    ]


# --------------------------------------------------------------- khóa

def test_generate_key_is_32_bytes_and_unique():
    first, second = ca.generate_encryption_key(), ca.generate_encryption_key()
    assert len(base64.b64decode(first)) == 32
    assert first != second
    assert ca.key_id(first) != ca.key_id(second)
    assert len(ca.key_id(first)) == 16


def test_parse_key_accepts_base64url_and_missing_padding():
    raw = bytes(range(32))
    urlsafe = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    assert ca.parse_encryption_key(urlsafe) == raw
    assert ca.parse_encryption_key(raw) == raw


@pytest.mark.parametrize("bad", [
    "", "   ", "không-phải-base64!!!",
    base64.b64encode(b"ngan").decode("ascii"),          # 4 byte
    base64.b64encode(bytes(31)).decode("ascii"),        # thiếu 1 byte
    base64.b64encode(bytes(33)).decode("ascii"),        # thừa 1 byte
])
def test_parse_key_rejects_bad_keys_without_leaking_value(bad):
    with pytest.raises(ca.CryptoConfigError) as excinfo:
        ca.parse_encryption_key(bad)
    if bad.strip():
        assert bad.strip() not in str(excinfo.value)


def test_load_key_from_env_and_missing_env(monkeypatch):
    monkeypatch.setenv(ca.ENCRYPTION_KEY_ENV, KEY_A)
    assert ca.load_encryption_key() == bytes(range(32))
    monkeypatch.delenv(ca.ENCRYPTION_KEY_ENV)
    with pytest.raises(ca.CryptoConfigError, match="DATA_ENCRYPTION_KEY"):
        ca.load_encryption_key()
    # Truyền environ giả để test không phụ thuộc môi trường thật.
    assert ca.load_encryption_key(environ={ca.ENCRYPTION_KEY_ENV: KEY_B}) \
        == bytes(range(32, 64))


# ------------------------------------------------------------ AES-GCM

@needs_crypto
@pytest.mark.parametrize("text", ["", "a", SECRET_TEXT, "x" * 5000])
def test_encrypt_decrypt_roundtrip(text):
    token = ca.encrypt_text(text, KEY_A)
    assert ca.is_encrypted_text(token)
    assert token.startswith("enc:v1:" + ca.key_id(KEY_A) + ":")
    assert ca.decrypt_text(token, KEY_A) == text


@needs_crypto
def test_ciphertext_hides_plaintext_and_nonce_is_random():
    first = ca.encrypt_text(SECRET_TEXT, KEY_A)
    second = ca.encrypt_text(SECRET_TEXT, KEY_A)
    assert first != second  # nonce ngẫu nhiên mỗi lần
    for token in (first, second):
        assert "ALPHA" not in token and "xíu" not in token
        assert ca.decrypt_text(token, KEY_A) == SECRET_TEXT


@needs_crypto
def test_key_from_env_when_not_passed(monkeypatch):
    monkeypatch.setenv(ca.ENCRYPTION_KEY_ENV, KEY_A)
    monkeypatch.delenv(ca.PREVIOUS_KEY_ENV, raising=False)
    token = ca.encrypt_text(SECRET_TEXT)
    assert ca.decrypt_text(token) == SECRET_TEXT


@needs_crypto
def test_tampered_ciphertext_and_wrong_key_fail():
    token = ca.encrypt_text(SECRET_TEXT, KEY_A)
    head, body = token.rsplit(":", 1)
    flipped = ("A" if body[10] != "A" else "B")
    tampered = f"{head}:{body[:10]}{flipped}{body[11:]}"
    with pytest.raises(ca.DecryptionError):
        ca.decrypt_text(tampered, KEY_A)
    with pytest.raises(ca.DecryptionError):
        ca.decrypt_text(token, KEY_B)


@needs_crypto
def test_associated_data_binds_ciphertext_to_context():
    token = ca.encrypt_text(SECRET_TEXT, KEY_A,
                            associated_data="ALPHA:rpt-1:draft")
    assert ca.decrypt_text(token, KEY_A,
                           associated_data="ALPHA:rpt-1:draft") == SECRET_TEXT
    # Chép bản mã sang báo cáo/project khác: giải mã thất bại.
    with pytest.raises(ca.DecryptionError):
        ca.decrypt_text(token, KEY_A, associated_data="BETA:rpt-9:draft")
    with pytest.raises(ca.DecryptionError):
        ca.decrypt_text(token, KEY_A)


@pytest.mark.parametrize("bad", ["", "văn bản thường", "enc:v1:abc",
                                 "enc:v2:" + "0" * 16 + ":AAAA",
                                 "enc:v1:" + "0" * 16 + ":!!!"])
def test_malformed_token_rejected(bad):
    assert not ca.is_encrypted_text(bad) or bad.endswith(":!!!")
    with pytest.raises(ca.DecryptionError):
        ca.decrypt_text(bad, KEY_A)


@needs_crypto
def test_missing_cryptography_reports_dependency(monkeypatch):
    monkeypatch.setitem(
        sys.modules, "cryptography.hazmat.primitives.ciphers.aead", None)
    with pytest.raises(ca.CryptoDependencyError, match="cryptography"):
        ca.encrypt_text(SECRET_TEXT, KEY_A)


# ------------------------------------------------------------ xoay khóa

@needs_crypto
def test_previous_key_still_decrypts_during_rotation(monkeypatch):
    old_token = ca.encrypt_text(SECRET_TEXT, KEY_A)
    # Khóa chính đã đổi sang B, khóa cũ A còn ở previous_keys/env.
    assert ca.decrypt_text(old_token, KEY_B,
                           previous_keys=[KEY_A]) == SECRET_TEXT
    monkeypatch.setenv(ca.ENCRYPTION_KEY_ENV, KEY_B)
    monkeypatch.setenv(ca.PREVIOUS_KEY_ENV, KEY_A)
    assert ca.decrypt_text(old_token) == SECRET_TEXT


@needs_crypto
def test_rotate_ciphertext_moves_to_new_key_idempotently():
    old_token = ca.encrypt_text(SECRET_TEXT, KEY_A,
                                associated_data="ALPHA:rpt-1")
    new_token = ca.rotate_ciphertext(
        old_token, old_key=KEY_A, new_key=KEY_B,
        associated_data="ALPHA:rpt-1")
    assert ca.token_key_id(new_token) == ca.key_id(KEY_B)
    assert ca.decrypt_text(new_token, KEY_B,
                           associated_data="ALPHA:rpt-1") == SECRET_TEXT
    with pytest.raises(ca.DecryptionError):
        ca.decrypt_text(new_token, KEY_A, associated_data="ALPHA:rpt-1")
    # Chạy lại script xoay khóa: token đã ở khóa mới giữ nguyên.
    assert ca.rotate_ciphertext(new_token, old_key=KEY_A, new_key=KEY_B,
                                associated_data="ALPHA:rpt-1") == new_token


@needs_crypto
def test_rotate_batch_and_failure_stops_whole_batch():
    tokens = [ca.encrypt_text(f"dòng {i}", KEY_A) for i in range(5)]
    rotated = ca.rotate_ciphertexts(tokens, old_key=KEY_A, new_key=KEY_B)
    assert [ca.decrypt_text(t, KEY_B) for t in rotated] == \
        [f"dòng {i}" for i in range(5)]
    with pytest.raises(ca.DecryptionError):
        ca.rotate_ciphertexts(tokens + ["enc:v1:" + "0" * 16 + ":AAAA"],
                              old_key=KEY_A, new_key=KEY_B)


# --------------------------------------------------------- chuỗi băm

def test_hash_chain_links_and_verifies():
    entries = sample_entries()
    chained = ca.chain_audit_entries(entries)
    assert chained[0]["prev_hash"] == ca.GENESIS_HASH
    for before, after in zip(chained, chained[1:], strict=False):
        assert after["prev_hash"] == before["entry_hash"]
    assert ca.verify_audit_chain(chained)
    detail = ca.verify_audit_chain_detailed(chained)
    assert detail["ok"] and detail["checked"] == 4
    assert detail["head_hash"] == ca.audit_head_hash(chained)
    # Dữ liệu gốc không bị sửa tại chỗ.
    assert all("entry_hash" not in e for e in entries)


def test_entry_hash_deterministic_regardless_of_key_order():
    entry = sample_entries()[0]
    reordered = dict(reversed(list(entry.items())))
    assert ca.compute_entry_hash(entry) == ca.compute_entry_hash(reordered)
    # Trường băm có sẵn bị bỏ qua khi tính lại (kiểm chứng dòng đã lưu).
    with_hash = dict(entry, entry_hash="f" * 64, prev_hash="e" * 64)
    assert ca.compute_entry_hash(with_hash) == ca.compute_entry_hash(entry)
    changed = dict(entry, actor="người-khác")
    assert ca.compute_entry_hash(changed) != ca.compute_entry_hash(entry)


def test_verify_detects_edit_delete_and_reorder():
    chained = ca.chain_audit_entries(sample_entries())

    edited = copy.deepcopy(chained)
    edited[1]["actor"] = "kẻ-sửa-nhật-ký"
    detail = ca.verify_audit_chain_detailed(edited)
    assert not detail["ok"] and detail["first_bad_index"] == 1

    deleted = chained[:2] + chained[3:]
    assert not ca.verify_audit_chain(deleted)

    reordered = [chained[0], chained[2], chained[1], chained[3]]
    assert not ca.verify_audit_chain(reordered)


def test_truncation_needs_external_anchor_to_detect():
    chained = ca.chain_audit_entries(sample_entries())
    head = ca.audit_head_hash(chained)
    truncated = chained[:3]
    # Chuỗi con tự nó vẫn khớp nhau...
    assert ca.verify_audit_chain(truncated)
    # ...nhưng so với điểm neo đã lưu bên ngoài thì lộ ngay.
    detail = ca.verify_audit_chain_detailed(
        truncated, expected_head_hash=head)
    assert not detail["ok"] and "điểm neo" in detail["reason"]
    assert ca.verify_audit_chain(chained, expected_head_hash=head)


def test_append_and_continue_existing_chain():
    chain = ca.chain_audit_entries(sample_entries()[:2])
    appended = ca.append_audit_entry(chain, sample_entries()[2])
    assert len(chain) == 3 and appended is chain[-1]
    assert ca.verify_audit_chain(chain)
    # Nối tiếp từ điểm neo của phần trước (vd nhật ký lưu theo tháng).
    rest = ca.chain_audit_entries(
        sample_entries()[3:], start_prev_hash=ca.audit_head_hash(chain))
    assert ca.verify_audit_chain(
        rest, start_prev_hash=ca.audit_head_hash(chain))
    assert ca.verify_audit_chain(chain + rest)


def test_empty_chain_and_bad_inputs():
    assert ca.verify_audit_chain([])
    assert ca.audit_head_hash([]) == ca.GENESIS_HASH
    assert ca.chain_audit_entries([]) == []
    with pytest.raises(ValueError, match="prev_hash"):
        ca.compute_entry_hash(sample_entries()[0], prev_hash="ngắn")
    with pytest.raises(TypeError):
        ca.compute_entry_hash({"detail": {"set", "không", "băm", "được"}})
    detail = ca.verify_audit_chain_detailed([{"action": "created"}])
    assert not detail["ok"] and detail["first_bad_index"] == 0
