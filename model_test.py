"""Compare candidate Groq models on the checked-in Roman Urdu sample."""

from __future__ import annotations

import json
from pathlib import Path

from groq import Groq
from pydantic import ValidationError

from config import get_settings
from parse import parse_messages_file
from reader import BatchExtraction, _build_batch_prompt, _system_prompt


def main() -> int:
    settings = get_settings()
    if not settings.groq_api_key:
        print("GROQ_API_KEY is missing. Add it to .env before running model_test.py.")
        return 2

    sample = Path(__file__).parent / "tests" / "data" / "roman_urdu_sample.txt"
    messages = parse_messages_file(sample)
    prompt = _build_batch_prompt(messages)
    models = ["openai/gpt-oss-20b", "openai/gpt-oss-120b", "qwen/qwen3.8-27b"]
    client = Groq(api_key=settings.groq_api_key, timeout=settings.model_timeout_seconds)

    for model in models:
        print(f"\nMODEL {model}")
        try:
            request_args = {
                "model": model,
                "temperature": 0,
                "response_format": {"type": "json_object"},
                "max_completion_tokens": settings.model_max_output_tokens,
                "messages": [
                    {"role": "system", "content": _system_prompt()},
                    {"role": "user", "content": prompt},
                ],
            }
            if model.startswith("openai/gpt-oss-"):
                request_args["reasoning_effort"] = settings.reasoning_effort
            response = client.chat.completions.create(**request_args)
            output = response.choices[0].message.content or "{}"
            try:
                parsed = BatchExtraction.model_validate_json(output)
                valid = True
                facts = [
                    {"id": msg.id, "kind": msg.kind, "items": [item.model_dump() for item in msg.items]}
                    for msg in parsed.messages
                ]
            except (ValidationError, ValueError) as exc:
                valid = False
                facts = {"validation_error": str(exc)}
            usage = response.usage
            print(json.dumps({
                "json_valid": valid,
                "extracted": facts,
                "output": output,
                "tokens": {
                    "prompt": getattr(usage, "prompt_tokens", None),
                    "completion": getattr(usage, "completion_tokens", None),
                    "total": getattr(usage, "total_tokens", None),
                },
            }, ensure_ascii=False, indent=2))
        except Exception as exc:  # candidate availability varies by Groq account
            print(json.dumps({"error": str(exc), "tokens": {"prompt": None, "completion": None, "total": None}}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
