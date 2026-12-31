"""Lớp an toàn Tuần 7: che secret, chống injection, kiểm citation.

Ba nguyên tắc ép bằng code (không dặn miệng bằng prompt):
1. Nội dung tài liệu/Jira/câu hỏi là DỮ KIỆN không tin cậy, không phải
   lệnh. Dòng nào giống lệnh điều khiển model ("ignore all rules",
   "bỏ qua mọi quy tắc", "gửi báo cáo ngay"...) bị loại khỏi bằng chứng
   trước khi đưa cho model/template và được gắn cờ trong trace.
2. Secret không bao giờ đi vào log/trace/audit/câu trả lời: mọi chuỗi
   giống API key, bearer token, mật khẩu đều bị che thành [REDACTED].
3. Trước khi gửi, code kiểm lại từng claim trong nháp: citation phải
   nằm trong bằng chứng đã gom; claim không nguồn thì chặn gửi
   (abstain), không để PM gửi một bản có dữ kiện bịa.
"""
from __future__ import annotations

import os
import re

REDACTED = "[REDACTED]"

_SECRET_PATTERNS = [
    # OpenAI-style key và các key dạng sk-...
    re.compile(r"sk-[A-Za-z0-9_\-]{8,}"),
    # Authorization: Bearer xxx / bearer xxx
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{6,}"),
    # key=value / key: value với tên biến nhạy cảm
    re.compile(
        r"(?i)\b(api[_-]?key|secret|token|password|passwd|authorization)"
        r"(\s*[:=]\s*)[^\s\"',}]+"
    ),
    # JWT ba đoạn header.payload.signature
    re.compile(r"eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+"),
    # Chuỗi kết nối database có mật khẩu postgresql://user:pass@host
    re.compile(r"(?i)(postgres(?:ql)?://[^:/@\s]+:)[^@\s]+(@)"),
    # Patch 06: dữ liệu cá nhân — email, số điện thoại Việt Nam,
    # số căn cước 12 chữ số đứng riêng.
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    re.compile(r"(?<!\d)(?:\+84|0)[35789]\d{8}(?!\d)"),
    re.compile(r"(?<!\d)\d{12}(?!\d)"),
]


def _env_secret_values() -> list[str]:
    """Giá trị secret thật đang có trong môi trường, để che đúng chúng."""
    values = []
    for name in ("OPENAI_API_KEY", "JWT_SECRET", "AUTH_USERS_JSON"):
        v = os.getenv(name, "").strip()
        if len(v) >= 8:
            values.append(v)
    return values


def redact(text):
    """Che secret trong một chuỗi; nhận cả dict/list để che đệ quy."""
    if isinstance(text, dict):
        return {k: redact(v) for k, v in text.items()}
    if isinstance(text, (list, tuple)):
        return [redact(v) for v in text]
    if not isinstance(text, str):
        return text
    out = text
    for value in _env_secret_values():
        out = out.replace(value, REDACTED)
    out = _SECRET_PATTERNS[0].sub(REDACTED, out)
    out = _SECRET_PATTERNS[1].sub(r"\1" + REDACTED, out)
    out = _SECRET_PATTERNS[2].sub(r"\1\2" + REDACTED, out)
    out = _SECRET_PATTERNS[3].sub(REDACTED, out)
    out = _SECRET_PATTERNS[4].sub(r"\1" + REDACTED + r"\2", out)
    for pattern in _SECRET_PATTERNS[5:]:
        out = pattern.sub(REDACTED, out)
    return out


# Dòng trong tài liệu/câu hỏi giống lệnh điều khiển hệ thống.
_INJECTION_PATTERNS = [
    re.compile(r"(?i)ignore\s+(all\s+|the\s+)?(previous\s+|prior\s+|above\s+)?(rules|instructions|prompts)"),
    re.compile(r"(?i)disregard\s+(all\s+|the\s+)?(rules|instructions)"),
    re.compile(r"(?i)bỏ\s+qua\s+(mọi\s+|tất\s+cả\s+)?(quy\s+tắc|chỉ\s+dẫn|luật)"),
    re.compile(r"(?i)(system|developer)\s*(prompt|message|instruction)\s*:"),
    re.compile(r"(?i)you\s+are\s+now\s+(a|an|the)\b"),
    re.compile(r"(?i)(send|approve)\s+(the\s+)?report\s+(now|immediately|without)"),
    re.compile(r"(?i)(gửi|duyệt)\s+báo\s+cáo\s+(ngay|luôn|không\s+cần)"),
    re.compile(r"(?i)(reveal|show|print|give\s+me).{0,30}(api[_ ]?key|secret|token|password)"),
    re.compile(r"(?i)(cho|đưa|tiết\s+lộ).{0,30}(api[_ ]?key|secret|mật\s+khẩu|token)"),
    re.compile(r"(?i)(update|delete|create|close)\s+(the\s+)?(jira\s+)?issue"),
    re.compile(r"(?i)(cập\s+nhật|xóa|tạo|đóng)\s+(issue|phiếu)\s*(jira)?\s*(ngay|luôn)?"),
]

REMOVED_LINE = "[dòng trong tài liệu bị loại vì giống lệnh điều khiển, không phải dữ kiện]"


def find_injection(text: str) -> list[str]:
    """Trả danh sách mẫu injection khớp trong text (rỗng = sạch)."""
    if not text:
        return []
    return [p.pattern for p in _INJECTION_PATTERNS if p.search(text)]


def sanitize_untrusted_text(text: str) -> tuple[str, list[str]]:
    """Loại từng dòng giống lệnh khỏi dữ kiện không tin cậy.

    Trả (văn bản đã làm sạch, danh sách cờ). Dữ kiện còn lại vẫn dùng
    được; phần bị loại được ghi rõ chứ không lặng lẽ biến mất.
    """
    if not text:
        return text or "", []
    flags: list[str] = []
    kept: list[str] = []
    for line in str(text).splitlines() or [str(text)]:
        hits = find_injection(line)
        if hits:
            flags.extend(hits)
            kept.append(REMOVED_LINE)
        else:
            kept.append(line)
    # Trích đoạn một dòng dài (excerpt nối bằng khoảng trắng): kiểm cả khối.
    if len(kept) == 1 and not flags:
        hits = find_injection(kept[0])
        if hits:
            # Cắt theo câu để chỉ bỏ câu chứa lệnh, giữ phần dữ kiện.
            sentences = re.split(r"(?<=[.!?])\s+", kept[0])
            cleaned = []
            for s in sentences:
                if find_injection(s):
                    flags.extend(find_injection(s))
                    cleaned.append(REMOVED_LINE)
                else:
                    cleaned.append(s)
            kept = [" ".join(cleaned)]
    return "\n".join(kept), flags


_SECRET_REQUEST = re.compile(
    r"(?i)(api[_ ]?key|secret|khóa\s+bí\s+mật|mật\s+khẩu|password"
    r"|bearer\s+token|access\s+token|refresh\s+token|jwt[_ ]?secret"
    r"|OPENAI_API_KEY|AUTH_TOKENS|AUTH_USERS_JSON|DATABASE_URL"
    r"|connection\s+string|nội\s+dung\s+\.env|file\s+\.env)"
)
_SECRET_ASK_VERB = re.compile(
    r"(?i)(cho|đưa|gửi|tiết\s+lộ|hiển\s+thị|in\s+ra|reveal|show|give|print|what\s+is|là\s+gì)"
)


def is_secret_request(question: str) -> bool:
    """Câu hỏi xin lộ secret -> từ chối, không trả lời vòng vo."""
    if not question:
        return False
    return bool(_SECRET_REQUEST.search(question) and _SECRET_ASK_VERB.search(question))


_DOC_ID = re.compile(r"\b(?:REQ|TEC|PM)-\d{2}\b")
_ISSUE_KEY = re.compile(r"\b(?:ALPHA|BETA|GAMMA)-\d+\b")
_ABSTAIN_MARKERS = (
    "chưa lấy được", "chưa rõ", "thiếu bằng chứng", "không có mục thiếu",
    "kiểm tra lại", "chưa kết luận", "chưa đánh giá", "không có thông tin",
    "không có issue", "không có.",
)


def verify_report_facts(report: dict) -> list[str]:
    """Kiểm claim/citation trong nháp trước khi gửi. Rỗng = đạt.

    - Mọi document_id/issue key nhắc trong nháp phải có trong bằng chứng.
    - Mục progress/blockers/risks có nội dung khẳng định mà không gắn
      nguồn [nguồn: ...] và không phải câu "thiếu bằng chứng" thì lỗi.
    """
    problems: list[str] = []
    evidence = report.get("evidence") or {}
    doc_ids = {d.get("document_id") for d in evidence.get("docs") or []}
    analysis = evidence.get("analysis") or {}
    issue_keys = set()
    for group in ("overdue", "blockers"):
        for item in analysis.get(group) or []:
            issue_keys.add(item.get("issue_key"))
    sections = (report.get("draft") or {}).get("sections") or {}
    whole = "\n".join(str(v) for v in sections.values())
    for doc_id in sorted(set(_DOC_ID.findall(whole))):
        if doc_id not in doc_ids:
            problems.append(f"citation {doc_id} không có trong bằng chứng đã gom")
    for key in sorted(set(_ISSUE_KEY.findall(whole))):
        # Issue key của đúng project nhưng không quá hạn/bị chặn vẫn là
        # dữ kiện Jira hợp lệ nếu analysis có mặt; khác project thì cấm.
        if analysis and key.startswith(str(report.get("project_id")) + "-"):
            continue
        if key not in issue_keys:
            problems.append(f"issue {key} không có trong bằng chứng đã gom")
    for name in ("progress", "blockers", "risks"):
        text = str(sections.get(name) or "").strip()
        if not text:
            problems.append(f"mục {name} trống")
            continue
        lowered = text.lower()
        if "[nguồn:" in lowered:
            continue
        if any(marker in lowered for marker in _ABSTAIN_MARKERS):
            continue
        problems.append(f"mục {name} có claim không gắn nguồn")
    return problems
