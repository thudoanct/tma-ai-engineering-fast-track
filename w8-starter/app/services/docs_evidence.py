"""Gom bằng chứng tài liệu của đúng project.

Đường chính: RAG pgvector (rag_evidence). Dự phòng: manifest tài
liệu — ưu tiên bản đóng gói kèm w8-starter ở data/documents/ để
staging chạy độc lập, sau đó manifest ở gốc kit. Chỉ lấy tài liệu
có project_id trùng quyền; trích đoạn kèm document_id làm citation.
Trích đoạn là dữ kiện không tin cậy: dòng giống lệnh điều khiển bị
loại và gắn cờ injection_flags (SEC-02). Không tìm thấy tài liệu ->
trả danh sách rỗng, workflow ghi missing evidence, không bịa citation.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from app.services.security import find_injection, sanitize_untrusted_text

KEYWORDS = ("uat", "sign-off", "risk", "deadline", "release", "blocker", "acceptance")

def find_manifest(explicit: str | Path | None = None) -> Path | None:
    if explicit:
        # Đường dẫn chỉ định rõ mà không tồn tại -> coi như thiếu tài liệu,
        # không tự rơi về manifest mặc định (test lỗi gài dựa vào điều này).
        p = Path(explicit)
        return p.resolve() if p.is_file() else None
    candidates = []
    if os.getenv("DOCS_MANIFEST"):
        candidates.append(Path(os.environ["DOCS_MANIFEST"]))
    here = Path(__file__).resolve()
    candidates += [
        here.parents[2] / "data" / "documents" / "manifest.json",  # đóng gói kèm w7
        here.parents[3] / "data" / "documents" / "manifest.json",  # gốc kit
        here.parents[2] / ".." / "data" / "documents" / "manifest.json",
        Path.cwd() / ".." / "data" / "documents" / "manifest.json",
        Path.cwd() / "data" / "documents" / "manifest.json",
    ]
    for c in candidates:
        try:
            if c.resolve().is_file():
                return c.resolve()
        except OSError:
            continue
    return None

def _excerpt(text: str, query: str | None = None) -> str:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if query:
        words = {w for w in query.lower().split() if len(w) >= 3}
        scored = sorted(
            lines,
            key=lambda ln: -len(words & set(ln.lower().split())))
        hits = [ln for ln in scored
                if words & set(ln.lower().split())][:3]
        if hits:
            return " ".join(hits)[:500]
    hits = [ln for ln in lines if any(k in ln.lower() for k in KEYWORDS)]
    chosen = hits[:3] or lines[:3]
    return " ".join(chosen)[:500]

def gather_docs_with_status(project_id: str, manifest_path: str | Path | None = None,
                            limit: int = 3,
                            query: str | None = None) -> tuple[list[dict], str | None]:
    """Trả (docs, cảnh báo). Chạy thật ưu tiên RAG pgvector Tuần 4 đúng đề
    "Combine Jira + RAG". Kho RAG không phản hồi/không có chunk thì vẫn
    đọc manifest dự phòng để demo không sập, NHƯNG cảnh báo rag_unavailable
    được trả về để workflow ghi rõ vào mục Thiếu bằng chứng và trace,
    không giấu lỗi (yêu cầu thêm: RAG outage phải nói rõ phần thiếu).
    Test/eval truyền manifest_path rõ ràng nên luôn đọc manifest,
    không gọi OpenAI/db thật và không có cảnh báo."""
    warning = None
    if manifest_path is None:
        try:
            from app.services.rag_evidence import gather_docs_rag
            docs = gather_docs_rag(project_id, limit=limit, query=query)
            if docs:
                return docs, None
            warning = "rag_unavailable: kho RAG không trả chunk nào"
        except Exception as exc:
            warning = f"rag_unavailable: kho RAG không phản hồi ({type(exc).__name__})"
    manifest = find_manifest(manifest_path)
    if manifest is None:
        return [], warning
    try:
        entries = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return [], warning
    kit_root = manifest.parents[2]  # .../data/documents/manifest.json -> gốc kit
    out = []
    for e in entries:
        if e.get("project_id") != project_id:
            continue
        doc_path = kit_root / e.get("path", "")
        excerpt = ""
        full_flags: list[str] = []
        try:
            full_text = doc_path.read_text(encoding="utf-8", errors="ignore")
            # Quét toàn văn để gắn cờ kể cả khi dòng lệnh không lọt vào excerpt.
            full_flags = find_injection(full_text)
            excerpt = _excerpt(full_text, query)
        except OSError:
            excerpt = ""
        excerpt, flags = sanitize_untrusted_text(excerpt)
        flags = sorted(set(flags) | set(full_flags))
        out.append({
            "document_id": e.get("doc_id"),
            "project_id": e.get("project_id"),
            "title": e.get("title"),
            "uat": e.get("uat"),
            "risk": e.get("risk"),
            "excerpt": excerpt,
            "injection_flags": flags,
            "source": "manifest_fallback" if warning else "manifest",
        })
        if len(out) >= limit:
            break
    return out, warning


def gather_docs(project_id: str, manifest_path: str | Path | None = None, limit: int = 3) -> list[dict]:
    docs, _warning = gather_docs_with_status(project_id, manifest_path, limit)
    return docs
