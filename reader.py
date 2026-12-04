"""Model reader: convert unstructured messages into typed records."""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from config import Settings
from groq_client import GroqClient, ModelCallError
from parse import ParsedMessage
from trace import TraceLogger


KNOWN_TYPES = {
	"capacity",
	"count",
	"rate",
	"price",
	"ratio",
	"rule_ratio",
	"duration",
	"weight_limit",
	"road_closure",
	"vehicle_restriction",
	"time_window",
	"fund_pool",
	"fund_release",
	"budget",
	"vehicle",
	"max_hours",
	"min_staffing",
	"requirement",
	"deadline",
	"other",
}


class ItemRecord(BaseModel):
	area: str
	type: str
	subject: str
	op: str
	value: str | float | int | None = None
	unit: str | None = None
	scope: str | None = None
	raw_quote: str


class MessageExtraction(BaseModel):
	id: str
	kind: Literal["fact", "proposal", "irrelevant"]
	sender: str
	date: str
	items: list[ItemRecord] = Field(default_factory=list)
	reason: str | None = None


class BatchExtraction(BaseModel):
	messages: list[MessageExtraction]


def _system_prompt() -> str:
	return (
		"Extract structured records from the supplied flood-relief messages only. "
		"Respond with a single valid JSON object only. No markdown. "
		"Do not invent or infer facts. Preserve unknown constraints as type=other and quote their exact wording. "
		"Return exactly one result for each supplied message and preserve its id. "
		"Use kind=irrelevant only when the message has no relief-planning relevance; "
		"use kind=proposal for a proposed operational action that affects the plan. "
		"Support English and Roman Urdu. Generic glossary: kal=tomorrow, aaj=today, "
		"band=closed, khula=open, zaroorat=need, ghanta=hour, roz=per day."
	)


def _build_batch_prompt(messages: list[ParsedMessage]) -> str:
	raw = [
		{
			"id": m.msg_id,
			"sender": m.sender,
			"channel": m.channel,
			"date": m.date,
			"raw_message": m.raw,
		}
		for m in messages
	]
	schema_hint = {
		"messages": [
			{
				"id": "string",
				"kind": "fact|proposal|irrelevant",
				"sender": "string",
				"date": "string",
				"items": [
					{
						"area": "shelter|food|transport|medical|budget|shifts|other",
						"type": "capacity|count|rate|price|ratio|duration|weight_limit|road_closure|vehicle_restriction|time_window|fund_pool|max_hours|min_staffing|requirement|deadline|other",
						"subject": "string",
						"op": "set|add|remove|increase|decrease|restrict|allow|close|open|window|needs|unknown",
						"value": "number or string or null",
						"unit": "string or null",
						"scope": "string or null",
						"raw_quote": "exact supporting phrase",
					}
				],
				"reason": "optional reason when irrelevant",
			}
		]
	}
	return (
		"Extract all messages into JSON matching this schema: "
		+ json.dumps(schema_hint, ensure_ascii=False)
		+ "\nInput messages:\n"
		+ json.dumps(raw, ensure_ascii=False)
	)


def _normalize_types(extraction: BatchExtraction) -> BatchExtraction:
	for msg in extraction.messages:
		fund_scopes = [
			str(item.scope or "")
			for item in msg.items
			if item.type.lower() in {"budget", "fund_pool"}
			and any(word in str(item.scope or "").lower() for word in ["food", "medical", "shelter", "transport"])
		]
		normalized_items = []
		for item in msg.items:
			original_type = item.type.lower()
			description = f"{item.subject} {item.scope or ''} {item.raw_quote}".lower()
			if original_type == "budget" and any(word in description for word in ["release", "released", "will be released"]):
				item.type = "fund_release"
				item.area = "budget"
				item.scope = _canonical_fund_scope(
					fund_scopes[0], item.area, fund_scopes[0]
				) if fund_scopes else str(item.scope or "unclassified")
			elif original_type == "budget" and any(word in description for word in ["fund", "commit", "grant"]):
				item.type = "fund_pool"
				item.area = "budget"
				item.scope = _canonical_fund_scope(description, item.area, item.scope)
			elif original_type == "vehicle" and "kg" in str(item.unit or "").lower():
				item.type = "weight_limit"
				item.area = "transport"
			elif (
				original_type == "requirement"
				and item.area.lower() == "shelter"
				and any(word in description for word in ["women", "children"])
				and "%" in str(item.value)
			):
				item.type = "ratio"
			if item.type not in KNOWN_TYPES:
				item.type = "other"
			if not item.raw_quote:
				item.raw_quote = ""
			normalized_items.append(item)
		msg.items = normalized_items
	return extraction


def _canonical_fund_scope(description: str, original_area: str, original_scope: str | None) -> str:
	text = f"{description} {original_area} {original_scope or ''}".lower()
	if "food" in text or "nutrition" in text:
		return "food"
	if "medical" in text or "medicine" in text:
		return "medical"
	if "shelter" in text and "transport" in text:
		return "shelter_transport"
	if "shelter" in text or "transport" in text:
		return "shelter_transport"
	return "unclassified"


def _try_call_and_validate(
	*,
	client: GroqClient,
	tracer: TraceLogger,
	model_name: str,
	prompt: str,
	max_output_tokens: int,
	allow_one_validation_retry: bool = True,
    deadline_monotonic: float | None = None,
    use_json_mode: bool = True,
) -> tuple[BatchExtraction | None, str | None, bool]:
	validation_attempts = 2 if allow_one_validation_retry else 1
	last_error: str | None = None
	validation_failed = False

	for _ in range(validation_attempts):
		try:
			system_prompt = _system_prompt()
			payload, _, _ = client.call_json(
				model_name=model_name,
				system_prompt=system_prompt,
				user_prompt=prompt,
				max_output_tokens=max_output_tokens,
				deadline_monotonic=deadline_monotonic,
				use_json_mode=use_json_mode,
				on_attempt=lambda output, tokens, error: tracer.add_model_call(
					model_name=model_name,
					area_tag="reading",
					input_text=f"SYSTEM:\n{system_prompt}\nUSER:\n{prompt}",
					output_text=output,
					usage=tokens,
					error=error,
				),
			)
			try:
				extracted = BatchExtraction.model_validate(payload)
				extracted = _normalize_types(extracted)
				return extracted, None, False
			except ValidationError as ve:
				validation_failed = True
				if tracer.calls:
					tracer.calls[-1].error = f"validation_error: {ve}"
				last_error = str(ve)
				continue
		except ModelCallError as exc:
			last_error = str(exc)
			validation_failed = "time budget exhausted" not in last_error.lower()
			if tracer.calls and tracer.calls[-1].model_name == model_name and tracer.calls[-1].error is None:
				tracer.calls[-1].error = str(exc)
			break

	return None, last_error, validation_failed


def extract_messages_with_fallback(
	*,
	messages: list[ParsedMessage],
	settings: Settings,
	tracer: TraceLogger,
	deadline_monotonic: float | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
	"""Return (extracted, unreadable)."""
	if not messages:
		return [], []

	try:
		client = GroqClient(settings)
	except ModelCallError as exc:
		return (
			[],
			[
				{
					"id": m.msg_id,
					"sender": m.sender,
					"date": m.date,
					"reason": str(exc),
					"raw": m.text,
				}
				for m in messages
			],
		)
	unreadable: list[dict[str, Any]] = []

	# Rule: first run reads all new messages in one batch; updates call this per single message.
	prompt = _build_batch_prompt(messages)
	extracted = None
	last_error = ""
	variants = [
		(settings.primary_model, True, True),
		(settings.primary_model, False, False),
		(settings.fallback_model, True, False),
		(settings.fallback_model, False, False),
	]
	for index, (model_name, use_json_mode, allow_validation_retry) in enumerate(variants):
		calls_before = len(tracer.calls)
		extracted, last_error, retry_recovery = _try_call_and_validate(
			client=client,
			tracer=tracer,
			model_name=model_name,
			prompt=prompt,
			max_output_tokens=settings.model_max_output_tokens,
			allow_one_validation_retry=allow_validation_retry,
			deadline_monotonic=deadline_monotonic,
			use_json_mode=use_json_mode,
		)
		if extracted is not None:
			break
		if not retry_recovery:
			break
		if index + 1 < len(variants) and len(tracer.calls) > calls_before:
			next_model, next_json_mode, _ = variants[index + 1]
			last_call = tracer.calls[-1]
			next_mode = "JSON mode" if next_json_mode else "JSON mode disabled"
			last_call.error = (last_call.error or "call failed") + f"; recovery retry: {next_model}, {next_mode}"
	if extracted is None:
			for msg in messages:
				unreadable.append(
					{
						"id": msg.msg_id,
						"sender": msg.sender,
						"date": msg.date,
						"reason": f"unreadable after configured model/mode attempts: {last_error}",
						"raw": msg.text,
					}
				)
			return [], unreadable

	by_id = {m.msg_id: m for m in messages}
	rows: list[dict[str, Any]] = []
	for result in extracted.messages:
		source = by_id.get(result.id)
		rows.append(
			{
				"id": result.id,
				"kind": result.kind,
				"sender": result.sender,
				"date": result.date,
				"items": [item.model_dump() for item in result.items],
				"reason": result.reason,
				"msg_hash": source.msg_hash if source else None,
				"text": source.text if source else "",
			}
		)

	missing_ids = set(by_id) - {r["id"] for r in rows}
	for msg_id in missing_ids:
		m = by_id[msg_id]
		unreadable.append(
			{
				"id": m.msg_id,
				"sender": m.sender,
				"date": m.date,
				"reason": "model response did not include this message",
				"raw": m.text,
			}
		)

	return rows, unreadable
