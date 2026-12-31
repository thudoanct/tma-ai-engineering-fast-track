"""Fixture dùng chung cho test Tuần 7-8.

manifest: kho tài liệu giả hai project để test RAG/phân quyền
mà không cần Docker hay OpenAI. Đặt ở conftest để mọi file test
dùng chung, không phải import fixture (tránh trùng tên F811).
"""
import json

import pytest


@pytest.fixture()
def manifest(tmp_path):
    docs = tmp_path / "data" / "documents"
    docs.mkdir(parents=True)
    (docs / "REQ-01.md").write_text(
        "UAT sign-off deadline 2026-11-20. Risk: identity service.", encoding="utf-8")
    (docs / "REQ-02.md").write_text("Beta UAT 2026-11-27.", encoding="utf-8")
    m = docs / "manifest.json"
    m.write_text(json.dumps([
        {"doc_id": "REQ-01", "project_id": "ALPHA", "title": "Alpha scope",
         "path": "data/documents/REQ-01.md", "uat": "2026-11-20", "risk": "identity"},
        {"doc_id": "REQ-02", "project_id": "BETA", "title": "Beta",
         "path": "data/documents/REQ-02.md", "uat": "2026-11-27", "risk": "webhook"},
    ]), encoding="utf-8")
    return m

