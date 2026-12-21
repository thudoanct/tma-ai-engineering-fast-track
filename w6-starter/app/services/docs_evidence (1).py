"""Gom bằng chứng tài liệu của đúng project từ manifest của kit.

Khi w6-starter nằm ở gốc kit, manifest ở ../data/documents/manifest.json.
Chỉ lấy tài liệu có project_id trùng quyền; trích đoạn kèm document_id
làm citation. Không tìm thấy manifest/tài liệu -> trả danh sách rỗng,
workflow ghi missing evidence, không bịa citation.
"""
from __future__ import annotations
import json, os
from pathlib import Path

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

def _excerpt(text: str) -> str:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    hits = [ln for ln in lines if any(k in ln.lower() for k in KEYWORDS)]
    chosen = hits[:3] or lines[:3]
    return " ".join(chosen)[:500]

def gather_docs(project_id: str, manifest_path: str | Path | None = None, limit: int = 3) -> list[dict]:
    # Chạy thật (không chỉ định manifest): ưu tiên RAG pgvector Tuần 4
    # đúng đề "Combine Jira + RAG"; db tắt/thiếu cấu hình thì rơi về
    # manifest dự phòng, workflow vẫn ghi missing nếu cả hai đều rỗng.
    # Test/eval truyền manifest_path rõ ràng nên luôn đọc manifest,
    # không gọi OpenAI/db thật.
    if manifest_path is None:
        try:
            from app.services.rag_evidence import gather_docs_rag
            docs = gather_docs_rag(project_id, limit=limit)
            if docs:
                return docs
        except Exception:
            pass
    manifest = find_manifest(manifest_path)
    if manifest is None:
        return []
    try:
        entries = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    kit_root = manifest.parents[2]  # .../data/documents/manifest.json -> gốc kit
    out = []
    for e in entries:
        if e.get("project_id") != project_id:
            continue
        doc_path = kit_root / e.get("path", "")
        excerpt = ""
        try:
            excerpt = _excerpt(doc_path.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            excerpt = ""
        out.append({
            "document_id": e.get("doc_id"),
            "project_id": e.get("project_id"),
            "title": e.get("title"),
            "uat": e.get("uat"),
            "risk": e.get("risk"),
            "excerpt": excerpt,
        })
        if len(out) >= limit:
            break
    return out
