"""Chunking Tuần 3 — theo slide 27: chunk 500-800 token, overlap vừa phải,
ghi đúng vị trí nguồn (offset) để Tuần 4 trích dẫn được.

Quy đổi thực dụng (không có tokenizer ở đây): 1 token ~ 0,75 từ tiếng
Anh, nên 500-800 token ~ 375-600 từ. Mốc mặc định: tối đa 550 từ/chunk,
overlap ~75 từ (~13%).

Cách cắt: ưu tiên ranh giới đoạn, rồi ranh giới câu; chỉ khi một câu
đơn lẻ quá dài mới cắt giữa câu theo từ. Mỗi chunk ghi start_char /
end_char sao cho text_goc[start_char:end_char] == chunk.text (sau khi
strip khoảng trắng ở hai đầu, offset đã trừ phần strip đó).
"""

import re

MAX_WORDS = 550
OVERLAP_WORDS = 75

_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")


def _sentences(paragraph: str) -> list[str]:
    parts = _SENTENCE_RE.split(paragraph.strip())
    return [p for p in parts if p]


def _word_count(text: str) -> int:
    return len(text.split())


def chunk_document(text: str, document_id: str, project_id: str) -> list[dict]:
    """Cắt một tài liệu thành các chunk kèm metadata. Trả về list dict
    với các key: chunk_id, document_id, project_id, text, start_char,
    end_char. Tài liệu rỗng -> []."""
    if not text or not text.strip():
        return []
    # Tách đoạn, giữ offset gốc của từng đoạn.
    paragraphs: list[tuple[int, str]] = []
    for m in re.finditer(r"[^\n]+", text):
        if m.group(0).strip():
            paragraphs.append((m.start(), m.group(0)))
    # Gom đoạn thành chunk theo ngân sách từ, cắt đoạn dài theo câu.
    units: list[tuple[int, int, str]] = []  # (start, end, text)
    for p_start, para in paragraphs:
        if _word_count(para) <= MAX_WORDS:
            units.append((p_start, p_start + len(para), para))
            continue
        offset = p_start
        for sent in _sentences(para):
            idx = text.find(sent, offset)
            if idx < 0:  # câu trùng lặp: tìm từ vị trí đoạn
                idx = text.find(sent, p_start)
            units.append((idx, idx + len(sent), sent))
            offset = idx + len(sent)
    chunks: list[dict] = []
    cur: list[tuple[int, int, str]] = []
    cur_words = 0

    def flush(cur_units: list[tuple[int, int, str]]) -> dict:
        start = cur_units[0][0]
        end = cur_units[-1][1]
        body = text[start:end]
        # Strip khoảng trắng đầu/cuối và chỉnh offset theo.
        stripped = body.strip()
        lead = len(body) - len(body.lstrip())
        return {
            "chunk_id": f"{document_id}-C{len(chunks) + 1:02d}",
            "document_id": document_id,
            "project_id": project_id,
            "text": stripped,
            "start_char": start + lead,
            "end_char": start + lead + len(stripped),
        }

    for unit in units:
        w = _word_count(unit[2])
        if cur and cur_words + w > MAX_WORDS:
            done = flush(cur)
            chunks.append(done)
            # Overlap: mang theo các câu cuối của chunk vừa rồi, tối đa
            # OVERLAP_WORDS từ, làm đầu chunk mới. Cắt theo câu (không
            # mang nguyên cả đoạn dài) để chunk mới không vượt ngân sách.
            carry: list[tuple[int, int, str]] = []
            carry_words = 0
            pos = done["end_char"]  # tìm ngược từ cuối chunk để câu
            for sent in reversed(_sentences(done["text"])):  # lặp lại cũng đúng vị trí
                sw = _word_count(sent)
                if carry and carry_words + sw > OVERLAP_WORDS:
                    break
                idx = text.rfind(sent, done["start_char"], pos)
                if idx < 0:
                    break
                carry.insert(0, (idx, idx + len(sent), sent))
                carry_words += sw
                pos = idx
            cur = carry
            cur_words = carry_words
        cur.append(unit)
        cur_words += w
    if cur:
        chunks.append(flush(cur))
    # Đánh lại chunk_id sau khi đã biết tổng số (flush dùng len(chunks)
    # lúc đang build nên id đã đúng thứ tự; giữ nguyên).
    return chunks
