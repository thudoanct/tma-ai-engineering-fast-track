"""Nơi duy nhất gọi OpenAI Chat kèm tool calling cho F02.

Theo mẫu các tuần trước: retry có giới hạn (tối đa 3 lần cho
429/timeout/5xx, chờ 1s rồi 2s + jitter), temperature=0, key và
model đọc từ .env. Model chat chính thức vẫn do AI Lead cấp —
chưa có thì chạy thử bằng key/model luyện tập và ghi rõ lượt thử.
"""

from __future__ import annotations

import os
import random
import time
from pathlib import Path

MAX_ATTEMPTS = 3
LLM_TIMEOUT_SECONDS = 30.0
BACKOFF_BASE_SECONDS = 1.0


class UpstreamError(Exception):
    """OpenAI lỗi sau khi đã retry hết lượt cho phép."""


def _load_prompt() -> str:
    path = Path(__file__).resolve().parents[2] / "prompts" / "w5_agent.md"
    return path.read_text(encoding="utf-8")


def system_message() -> dict:
    return {"role": "system", "content": _load_prompt()}


def chat_with_tools(messages: list[dict], tools: list[dict]) -> dict:
    """Một lượt gọi model. Trả về message dạng dict:

    {"content": str|None,
     "tool_calls": [{"id": ..., "name": ..., "arguments": "<json str>"}]}
    """
    from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI

    model = os.getenv("OPENAI_MODEL", "").strip()
    if not model or model == "choose_approved_model":
        raise UpstreamError(
            "OPENAI_MODEL chưa được đặt trong .env (chờ AI Lead cấp "
            "model chính thức, hoặc đặt model luyện tập cho lượt thử)."
        )
    client = OpenAI(timeout=LLM_TIMEOUT_SECONDS, max_retries=0)

    last_exc: Exception | None = None
    for attempt in range(MAX_ATTEMPTS):
        try:
            resp = client.chat.completions.create(
                model=model,
                messages=messages,
                tools=tools,
                temperature=0,
            )
            msg = resp.choices[0].message
            return {
                "content": msg.content,
                "tool_calls": [
                    {
                        "id": tc.id,
                        "name": tc.function.name,
                        "arguments": tc.function.arguments,
                    }
                    for tc in (msg.tool_calls or [])
                ],
            }
        except (APITimeoutError, APIConnectionError) as exc:
            last_exc = exc
        except APIStatusError as exc:
            if exc.status_code != 429 and exc.status_code < 500:
                raise UpstreamError(f"OpenAI {exc.status_code}: {exc}") from exc
            last_exc = exc
        if attempt < MAX_ATTEMPTS - 1:
            time.sleep(BACKOFF_BASE_SECONDS * (2**attempt) + random.uniform(0, 0.3))
    raise UpstreamError(f"OpenAI không phản hồi sau {MAX_ATTEMPTS} lần thử: {last_exc}")
