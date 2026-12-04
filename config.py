"""Configuration loaded from environment for the flood relief planner."""

from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv


load_dotenv()


@dataclass(frozen=True)
class Settings:
    """Runtime configuration with safe defaults for hackathon demo use."""

    groq_api_key: str = os.getenv("GROQ_API_KEY", "")
    primary_model: str = os.getenv("PRIMARY_MODEL", "openai/gpt-oss-20b")
    fallback_model: str = os.getenv("FALLBACK_MODEL", "openai/gpt-oss-120b")
    reasoning_effort: str = os.getenv("MODEL_REASONING_EFFORT", "low")
    temperature: float = float(os.getenv("MODEL_TEMPERATURE", "0"))
    model_timeout_seconds: float = float(os.getenv("MODEL_TIMEOUT_SECONDS", "25"))
    first_run_timeout_seconds: float = float(os.getenv("FIRST_RUN_TIMEOUT_SECONDS", "110"))
    update_timeout_seconds: float = float(os.getenv("UPDATE_TIMEOUT_SECONDS", "55"))
    max_retries: int = int(os.getenv("MODEL_MAX_RETRIES", "2"))
    retry_backoff_seconds: float = float(os.getenv("MODEL_RETRY_BACKOFF_SECONDS", "1.5"))
    model_max_output_tokens: int = int(os.getenv("MODEL_MAX_OUTPUT_TOKENS", "4000"))
    state_file: str = os.getenv("STATE_FILE", "state.json")
    plan_file: str = os.getenv("PLAN_FILE", "plan.json")
    trace_file: str = os.getenv("TRACE_FILE", "trace.txt")
    report_file: str = os.getenv("REPORT_FILE", "report.html")


def get_settings() -> Settings:
    return Settings()
