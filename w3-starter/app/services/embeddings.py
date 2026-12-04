"""Embedding Tuần 3 — nơi duy nhất gọi OpenAI Embeddings.

Model embedding KHÔNG có trong .env.example của kit (chỉ có
OPENAI_MODEL cho chat) và slide chỉ ghi "OpenAI Embeddings", nên
không tự đặt tên model rồi coi là đã duyệt: tên model đọc từ biến
OPENAI_EMBEDDING_MODEL trong .env; chưa đặt thì báo lỗi rõ ràng
thay vì chạy bằng model mặc định không ai duyệt.
Hỏi AI Lead model embedding được duyệt (gợi ý hỏi: text-embedding-3-small,
1536 chiều) rồi mới đo chính thức.
"""

import os

EMBEDDING_DIM = 1536  # khớp text-embedding-3-small; đổi theo model được duyệt


def get_embedding_model() -> str:
    model = os.environ.get("OPENAI_EMBEDDING_MODEL", "").strip()
    if not model or model == "choose_approved_model":
        raise RuntimeError(
            "Chưa đặt OPENAI_EMBEDDING_MODEL trong .env — hỏi AI Lead "
            "model embedding được duyệt rồi đặt vào, không dùng model mặc định."
        )
    return model


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Nhúng một loạt text trong 1 lần gọi. Import openai lười để test
    không cần API key vẫn chạy được (test dùng hàm giả)."""
    from openai import OpenAI

    client = OpenAI(api_key=os.environ.get("OPENAI_API_KEY"))
    resp = client.embeddings.create(model=get_embedding_model(), input=texts)
    return [list(item.embedding) for item in resp.data]
