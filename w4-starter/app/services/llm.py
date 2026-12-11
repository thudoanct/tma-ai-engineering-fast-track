"""Grounded LLM call Tuần 4 — nơi duy nhất gọi OpenAI Chat cho F01.

Design rules — theo mẫu Tuần 2 (app/services/llm.py của w2-starter)
và slide 24:
- Structured output: yêu cầu JSON khớp ``GroundedAnswer`` và validate
  lại bằng Pydantic phía mình. Model trả đúng khuôn chưa đủ — quy tắc
  "không bịa" còn được code ép thêm ở app/services/rag.py (citation
  phải trỏ đúng chunk đã đưa vào prompt).
- Bounded retry: tối đa 3 lần cho lỗi thoáng qua (429 / timeout /
  5xx). Backoff 1s rồi 2s (+ jitter), tôn trọng Retry-After.
  Client tạo với ``max_retries=0`` để retry không lồng nhau.
- 400/422-style client errors không retry.
- Key + model đọc từ ``.env``; model chưa đặt (còn placeholder
  'choose_approved_model') thì báo lỗi rõ thay vì chạy model mặc định.
  Model chat chính thức vẫn do AI Lead cấp — chưa có thì chỉ chạy
  thử bằng key/model luyện tập và ghi rõ là lượt thử.
"""

from __future__ import annotations

import json
import os
import random
import time
from pathlib import Path

from app.schemas import GroundedAnswer

MAX_ATTEMPTS = 3
LLM_TIMEOUT_SECONDS = 20.0
BACKOFF_BASE_SECONDS = 1.0


class UpstreamTimeout(Exception):
    """The LLM call timed out even after the bounded retries."""


class UpstreamRateLimited(Exception):
    """The LLM kept returning 429 after the bounded retries."""


class UpstreamError(Exception):
    """The LLM returned a 5xx (or another non-retryable upstream error)."""


class InvalidUpstreamResponse(Exception):
    """The model replied, but its output did not validate as GroundedAnswer."""


def _load_prompt() -> str:
    prompt_path = Path(__file__).resolve().parent.parent.parent / "prompts" / "w4_grounded.md"
    return prompt_path.read_text(encoding="utf-8")


def _get_client():
    """Build the OpenAI client lazily so importing this module never
    needs an API key (tests that mock ``answer_with_evidence`` import fine)."""
    from dotenv import load_dotenv
    from openai import OpenAI

    load_dotenv()
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise UpstreamError("OPENAI_API_KEY is not set in .env")
    return OpenAI(api_key=api_key, max_retries=0)


def _sleep_with_backoff(attempt: int, retry_after: float | None) -> None:
    if retry_after is not None:
        time.sleep(retry_after)
        return
    delay = BACKOFF_BASE_SECONDS * (2 ** (attempt - 1))
    delay += random.uniform(0, 0.5)  # jitter
    time.sleep(delay)


def _retry_after_seconds(error: Exception) -> float | None:
    response = getattr(error, "response", None)
    headers = getattr(response, "headers", None) or {}
    raw = headers.get("retry-after") or headers.get("Retry-After")
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _is_rate_limit(error: Exception) -> bool:
    status = getattr(error, "status_code", None)
    return status == 429 or "429" in type(error).__name__ or "RateLimit" in type(error).__name__


def _is_timeout(error: Exception) -> bool:
    return "Timeout" in type(error).__name__ or "timeout" in str(error).lower()


def _is_server_error(error: Exception) -> bool:
    status = getattr(error, "status_code", None)
    return isinstance(status, int) and 500 <= status < 600


def _format_evidence(chunks: list[dict]) -> str:
    lines = []
    for c in chunks:
        lines.append(
            f"[{c['chunk_id']} | {c['document_id']} | project {c['project_id']}] "
            f"{c['text']}"
        )
    return "\n".join(lines)


def answer_with_evidence(question: str, chunks: list[dict]) -> GroundedAnswer:
    """Send one question + its evidence chunks to the model and return
    the validated grounded answer."""
    client = _get_client()
    model = os.environ.get("OPENAI_MODEL", "")
    if not model or model == "choose_approved_model":
        raise UpstreamError(
            "OPENAI_MODEL is not set to a real model in .env "
            "(still the placeholder 'choose_approved_model')"
        )
    user_content = (
        f"Question: {question}\n\nEvidence passages (use ONLY these):\n"
        f"{_format_evidence(chunks)}"
    )

    last_error: Exception | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = client.chat.completions.create(
                model=model,
                temperature=0,
                timeout=LLM_TIMEOUT_SECONDS,
                messages=[
                    {"role": "system", "content": _load_prompt()},
                    {"role": "user", "content": user_content},
                ],
                response_format={"type": "json_object"},
            )
            raw = response.choices[0].message.content or ""
            try:
                return GroundedAnswer.model_validate_json(raw)
            except Exception as exc:
                raise InvalidUpstreamResponse(
                    f"Model output did not match GroundedAnswer: {raw[:200]}"
                ) from exc
        except InvalidUpstreamResponse:
            raise
        except Exception as exc:  # transient upstream failure: maybe retry
            last_error = exc
            if attempt == MAX_ATTEMPTS:
                break
            if _is_rate_limit(exc) or _is_timeout(exc) or _is_server_error(exc):
                _sleep_with_backoff(attempt, _retry_after_seconds(exc))
                continue
            raise UpstreamError(str(exc)) from exc

    assert last_error is not None
    if _is_rate_limit(last_error):
        raise UpstreamRateLimited(str(last_error)) from last_error
    if _is_timeout(last_error):
        raise UpstreamTimeout(str(last_error)) from last_error
    raise UpstreamError(str(last_error)) from last_error
