"""Trace logging for model calls and decision history."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional


@dataclass
class TokenUsage:
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    total_tokens: Optional[int] = None


def _format_tokens(value: int | None) -> str:
    return str(value) if value is not None else "not reported"


@dataclass
class ModelCallRecord:
    call_no: int
    timestamp_utc: str
    model_name: str
    area_tag: str
    input_text: str
    output_text: str
    usage: TokenUsage
    error: Optional[str] = None


@dataclass
class DecisionRecord:
    timestamp_utc: str
    message_id: Optional[str]
    rule: str
    decision: str
    details: str


@dataclass
class TraceLogger:
    """In-memory trace for one run."""

    calls: list[ModelCallRecord] = field(default_factory=list)
    decisions: list[DecisionRecord] = field(default_factory=list)

    def _now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    def next_call_no(self) -> int:
        return len(self.calls) + 1

    def add_model_call(
        self,
        *,
        model_name: str,
        area_tag: str,
        input_text: str,
        output_text: str,
        usage: TokenUsage,
        error: Optional[str] = None,
    ) -> ModelCallRecord:
        record = ModelCallRecord(
            call_no=self.next_call_no(),
            timestamp_utc=self._now(),
            model_name=model_name,
            area_tag=area_tag,
            input_text=input_text,
            output_text=output_text,
            usage=usage,
            error=error,
        )
        self.calls.append(record)
        return record

    def add_decision(
        self,
        *,
        message_id: Optional[str],
        rule: str,
        decision: str,
        details: str,
    ) -> None:
        self.decisions.append(
            DecisionRecord(
                timestamp_utc=self._now(),
                message_id=message_id,
                rule=rule,
                decision=decision,
                details=details,
            )
        )

    def total_tokens_this_run(self) -> TokenUsage:
        def reported_sum(field_name: str) -> int | None:
            values = [getattr(call.usage, field_name) for call in self.calls]
            reported_values = [value for value in values if value is not None]
            return sum(reported_values)  # failed calls have no reported usage and are excluded

        return TokenUsage(
            prompt_tokens=reported_sum("prompt_tokens"),
            completion_tokens=reported_sum("completion_tokens"),
            total_tokens=reported_sum("total_tokens"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "calls": [asdict(c) for c in self.calls],
            "decisions": [asdict(d) for d in self.decisions],
            "totals": asdict(self.total_tokens_this_run()),
        }

    def to_text(self) -> str:
        lines: list[str] = []
        lines.append("=== MODEL TRACE ===")
        for c in self.calls:
            lines.append(f"CALL #{c.call_no}")
            lines.append(f"time_utc: {c.timestamp_utc}")
            lines.append(f"model: {c.model_name}")
            lines.append(f"area: {c.area_tag}")
            lines.append(f"input: {c.input_text}")
            lines.append(f"output: {c.output_text}")
            lines.append(
                "tokens: "
                f"prompt={_format_tokens(c.usage.prompt_tokens)}, "
                f"completion={_format_tokens(c.usage.completion_tokens)}, "
                f"total={_format_tokens(c.usage.total_tokens)}"
            )
            if c.error:
                lines.append(f"error: {c.error}")
            lines.append("-")

        totals = self.total_tokens_this_run()
        lines.append("")
        lines.append("=== DECISION LOG ===")
        for d in self.decisions:
            lines.append(f"time_utc: {d.timestamp_utc}")
            lines.append(f"msg_id: {d.message_id}")
            lines.append(f"rule: {d.rule}")
            lines.append(f"decision: {d.decision}")
            lines.append(f"details: {d.details}")
            lines.append("-")

        lines.append("TOTAL TOKENS (this run)")
        lines.append(
            "tokens: "
            f"prompt={totals.prompt_tokens}, "
            f"completion={totals.completion_tokens}, "
            f"total={totals.total_tokens}"
        )

        return "\n".join(lines) + "\n"


def trace_history_to_text(history: list[dict[str, Any]]) -> str:
    """Render full multi-run trace history for final submission upload."""
    lines: list[str] = []
    for run_idx, run in enumerate(history, start=1):
        lines.append(f"===== RUN #{run_idx} =====")
        lines.append("=== MODEL TRACE ===")
        calls = run.get("calls", [])
        for c in calls:
            usage = c.get("usage", {})
            lines.append(f"CALL #{c.get('call_no')}")
            lines.append(f"time_utc: {c.get('timestamp_utc')}")
            lines.append(f"model: {c.get('model_name')}")
            lines.append(f"area: {c.get('area_tag')}")
            lines.append(f"input: {c.get('input_text')}")
            lines.append(f"output: {c.get('output_text')}")
            lines.append(
                "tokens: "
                f"prompt={usage.get('prompt_tokens') if usage.get('prompt_tokens') is not None else 'not reported'}, "
                f"completion={usage.get('completion_tokens') if usage.get('completion_tokens') is not None else 'not reported'}, "
                f"total={usage.get('total_tokens') if usage.get('total_tokens') is not None else 'not reported'}"
            )
            if c.get("error"):
                lines.append(f"error: {c.get('error')}")
            lines.append("-")

        totals = run.get("totals", {})
        lines.append("")
        lines.append("=== DECISION LOG ===")
        for d in run.get("decisions", []):
            lines.append(f"time_utc: {d.get('timestamp_utc')}")
            lines.append(f"msg_id: {d.get('message_id')}")
            lines.append(f"rule: {d.get('rule')}")
            lines.append(f"decision: {d.get('decision')}")
            lines.append(f"details: {d.get('details')}")
            lines.append("-")
        lines.append("TOTAL TOKENS (this run)")
        lines.append(
            "tokens: "
            f"prompt={totals.get('prompt_tokens')}, "
            f"completion={totals.get('completion_tokens')}, "
            f"total={totals.get('total_tokens')}"
        )
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"
