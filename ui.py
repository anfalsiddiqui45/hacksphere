"""Rich terminal output rendering."""

from __future__ import annotations

from rich.console import Console
from rich.panel import Panel
from rich.table import Table


def _kv_table(title: str, data: dict) -> Table:
	t = Table(title=title)
	t.add_column("Key")
	t.add_column("Value")
	for k, v in data.items():
		t.add_row(str(k), str(v))
	return t


def render_terminal_output(
	*,
	plan: dict,
	trace_dict: dict,
	rejected: list[dict],
	stale: list[dict],
	irrelevant: list[dict],
	expected_model_areas: list[str],
) -> None:
	console = Console()
	console.print(Panel(f"Expected model areas before run: {expected_model_areas}", title="Model Areas"))

	for area in ["shelter", "food", "transport", "medical", "budget", "shifts"]:
		section = plan.get(area, {})
		if isinstance(section, dict):
			preview = {k: v for k, v in section.items() if k not in {"schedule", "assignments", "items", "camps"}}
			console.print(Panel(_kv_table(area.title(), preview), title=f"Area: {area}"))

	trace_table = Table(title="Trace")
	trace_table.add_column("#")
	trace_table.add_column("Model")
	trace_table.add_column("Area")
	trace_table.add_column("Prompt")
	trace_table.add_column("Completion")
	trace_table.add_column("Total")
	for call in trace_dict.get("calls", []):
		usage = call.get("usage", {})
		trace_table.add_row(
			str(call.get("call_no")),
			str(call.get("model_name")),
			str(call.get("area_tag")),
			str(usage.get("prompt_tokens") if usage.get("prompt_tokens") is not None else "not reported"),
			str(usage.get("completion_tokens") if usage.get("completion_tokens") is not None else "not reported"),
			str(usage.get("total_tokens") if usage.get("total_tokens") is not None else "not reported"),
		)
	console.print(trace_table)

	flags = Table(title="Rejected / Stale / Irrelevant")
	flags.add_column("Type")
	flags.add_column("Message ID")
	flags.add_column("Reason")
	for row in rejected:
		flags.add_row("rejected", str(row.get("id")), str(row.get("reason")))
	for row in stale:
		flags.add_row("stale", str(row.get("id")), str(row.get("reason")))
	for row in irrelevant:
		flags.add_row("irrelevant", str(row.get("id")), str(row.get("reason")))
	console.print(flags)

	totals = trace_dict.get("totals", {})
	console.print(
		Panel(
			(
				f"TOTAL TOKENS (this run): prompt={totals.get('prompt_tokens')}, "
				f"completion={totals.get('completion_tokens')}, total={totals.get('total_tokens')}"
			),
			title="Tokens",
		)
	)
