"""Nơi duy nhất gọi OpenAI để soạn nháp báo cáo tuần (F03).

temperature=0, retry tối đa 3 lần cho 429/timeout/5xx. Thiếu key/model
hoặc lỗi hết lượt -> UpstreamError; workflow bắt lỗi này và soạn nháp
khung bằng template Python, không sập quy trình (partial failure).
"""
from __future__ import annotations
import json, os, random, time
from pathlib import Path

MAX_ATTEMPTS = 3

class UpstreamError(Exception):
    pass

def _load_prompt() -> str:
    path = Path(__file__).resolve().parents[2] / "prompts" / "w6_report.md"
    return path.read_text(encoding="utf-8")

def draft_report(evidence: dict) -> str:
    from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI
    model = os.getenv("OPENAI_MODEL", "").strip()
    if not model or model == "choose_approved_model" or not os.getenv("OPENAI_API_KEY"):
        raise UpstreamError("OPENAI_API_KEY/OPENAI_MODEL chưa đặt trong .env")
    client = OpenAI(timeout=30.0, max_retries=0)
    messages = [
        {"role": "system", "content": _load_prompt()},
        {"role": "user", "content": "Evidence JSON:\n" + json.dumps(evidence, ensure_ascii=False)},
    ]
    last = None
    for attempt in range(MAX_ATTEMPTS):
        try:
            resp = client.chat.completions.create(model=model, messages=messages, temperature=0)
            return resp.choices[0].message.content or ""
        except (APITimeoutError, APIConnectionError) as exc:
            last = exc
        except APIStatusError as exc:
            if exc.status_code != 429 and exc.status_code < 500:
                raise UpstreamError(f"OpenAI {exc.status_code}: {exc}") from exc
            last = exc
        if attempt < MAX_ATTEMPTS - 1:
            time.sleep(1.0 * (2 ** attempt) + random.uniform(0, 0.3))
    raise UpstreamError(f"OpenAI không phản hồi sau {MAX_ATTEMPTS} lần thử: {last}")
