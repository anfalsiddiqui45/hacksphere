"""Resilient Groq client wrapper with honest usage capture."""

from __future__ import annotations

import json
import re
import time
from typing import Any, Callable

from groq import Groq

from config import Settings
from trace import TokenUsage


class ModelCallError(Exception):
    pass


def _parse_json_object(content: str) -> dict[str, Any]:
    """Decode a JSON object, allowing surrounding reasoning text in non-JSON mode."""
    try:
        payload = json.loads(content)
        if isinstance(payload, dict):
            return payload
    except json.JSONDecodeError:
        pass

    cleaned = content.strip()
    cleaned = re.sub(r"<think>.*?</think>", "", cleaned, flags=re.DOTALL).strip()
    cleaned = cleaned.strip("` \n\r\t")
    decoder = json.JSONDecoder()
    for index, char in enumerate(cleaned):
        if char != "{":
            continue
        try:
            payload, _ = decoder.raw_decode(cleaned[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            return payload
    raise ValueError("model response did not contain a valid JSON object")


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
        use_json_mode: bool = True,
    ) -> tuple[dict[str, Any], TokenUsage, str]:
        last_error: Exception | None = None

        for attempt in range(self.settings.max_retries + 1):
            remaining = (
                deadline_monotonic - time.monotonic()
                if deadline_monotonic is not None else self.settings.model_timeout_seconds
            )
            if remaining <= 0:
                last_error = ModelCallError("run time budget exhausted before model call")
                break
            reported = False
            request_started = False
            try:
                call_client = self.client.with_options(timeout=min(self.settings.model_timeout_seconds, remaining))
                request_args: dict[str, Any] = {
                    "model": model_name,
                    "temperature": self.settings.temperature,
                    "max_completion_tokens": max_output_tokens,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                }
                if model_name.startswith("openai/gpt-oss-"):
                    request_args["reasoning_effort"] = getattr(self.settings, "reasoning_effort", "low")
                if use_json_mode:
                    request_args["response_format"] = {"type": "json_object"}
                request_started = True
                response = call_client.chat.completions.create(**request_args)

                content = response.choices[0].message.content or "{}"
                usage = TokenUsage(
                    prompt_tokens=getattr(response.usage, "prompt_tokens", None),
                    completion_tokens=getattr(response.usage, "completion_tokens", None),
                    total_tokens=getattr(response.usage, "total_tokens", None),
                )
                if on_attempt:
                    on_attempt(content, usage, None)
                reported = True
                payload = _parse_json_object(content)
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
                if on_attempt and not reported and request_started:
                    status = "call failed; transport retrying" if retrying else "call failed"
                    on_attempt("", TokenUsage(), f"{status}: {exc}")
                if retrying:
                    backoff = self.settings.retry_backoff_seconds * (2**attempt)
                    if deadline_monotonic is not None:
                        backoff = min(backoff, max(0.0, deadline_monotonic - time.monotonic()))
                    time.sleep(backoff)
                    continue
                break

        raise ModelCallError(f"Model call failed after retries: {last_error}")
