"""Resilient Groq client wrapper with honest usage capture."""

from __future__ import annotations

import json
import time
from typing import Any, Callable

from groq import Groq

from config import Settings
from trace import TokenUsage


class ModelCallError(Exception):
    pass


class GroqClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        if not settings.groq_api_key:
            raise ModelCallError("GROQ_API_KEY is missing. Add it to .env before running.")
        self.client = Groq(api_key=settings.groq_api_key, timeout=settings.model_timeout_seconds)

    def call_json(
        self,
        *,
        model_name: str,
        system_prompt: str,
        user_prompt: str,
        max_output_tokens: int = 1200,
        on_attempt: Callable[[str, TokenUsage, str | None], None] | None = None,
        deadline_monotonic: float | None = None,
    ) -> tuple[dict[str, Any], TokenUsage, str]:
        last_error: Exception | None = None

        for attempt in range(self.settings.max_retries + 1):
            reported = False
            try:
                remaining = (
                    deadline_monotonic - time.monotonic()
                    if deadline_monotonic is not None else self.settings.model_timeout_seconds
                )
                if remaining <= 0:
                    raise ModelCallError("run time budget exhausted before model call")
                call_client = self.client.with_options(timeout=min(self.settings.model_timeout_seconds, remaining))
                response = call_client.chat.completions.create(
                    model=model_name,
                    temperature=self.settings.temperature,
                    response_format={"type": "json_object"},
                    max_completion_tokens=max_output_tokens,
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                )

                content = response.choices[0].message.content or "{}"
                usage = TokenUsage(
                    prompt_tokens=getattr(response.usage, "prompt_tokens", None),
                    completion_tokens=getattr(response.usage, "completion_tokens", None),
                    total_tokens=getattr(response.usage, "total_tokens", None),
                )
                if on_attempt:
                    on_attempt(content, usage, None)
                reported = True
                payload = json.loads(content)
                return payload, usage, content
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                err_text = str(exc).lower()
                is_retryable = (
                    "429" in err_text
                    or "rate" in err_text
                    or "timeout" in err_text
                    or "timed out" in err_text
                    or "temporar" in err_text
                )
                retrying = attempt < self.settings.max_retries and is_retryable
                if on_attempt and not reported:
                    status = "call failed; retrying" if retrying else "call failed; no retry remaining"
                    on_attempt("", TokenUsage(), f"{status}: {exc}")
                if retrying:
                    backoff = self.settings.retry_backoff_seconds * (2**attempt)
                    if deadline_monotonic is not None:
                        backoff = min(backoff, max(0.0, deadline_monotonic - time.monotonic()))
                    time.sleep(backoff)
                    continue
                break

        raise ModelCallError(f"Model call failed after retries: {last_error}")
