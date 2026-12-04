"""Resilient Groq client wrapper with honest usage capture."""

from __future__ import annotations

import json
import time
from typing import Any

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
    ) -> tuple[dict[str, Any], TokenUsage, str]:
        last_error: Exception | None = None

        for attempt in range(self.settings.max_retries + 1):
            try:
                response = self.client.chat.completions.create(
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
                payload = json.loads(content)
                usage = TokenUsage(
                    prompt_tokens=getattr(response.usage, "prompt_tokens", None),
                    completion_tokens=getattr(response.usage, "completion_tokens", None),
                    total_tokens=getattr(response.usage, "total_tokens", None),
                )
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
                if attempt < self.settings.max_retries and is_retryable:
                    backoff = self.settings.retry_backoff_seconds * (2**attempt)
                    time.sleep(backoff)
                    continue
                break

        raise ModelCallError(f"Model call failed after retries: {last_error}")
