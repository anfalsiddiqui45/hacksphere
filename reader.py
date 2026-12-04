"""Model reader: convert unstructured messages into typed records."""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from config import Settings
from groq_client import GroqClient, ModelCallError
from parse import ParsedMessage
from trace import TokenUsage, TraceLogger


KNOWN_TYPES = {
	"capacity",
	"count",
	"rate",
	"price",
	"rule_ratio",
	"duration",
	"weight_limit",
	"road_closure",
	"vehicle_restriction",
	"time_window",
	"fund_pool",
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
		"You extract structured records from flood-relief messages. "
		"Return compact JSON only. No markdown. "
		"Do not invent data; preserve unknown constraints as type=other with raw_quote. "
		"Support English and Roman Urdu."
	)


def _build_batch_prompt(messages: list[ParsedMessage]) -> str:
	raw = [
		{
			"id": m.msg_id,
			"sender": m.sender,
			"channel": m.channel,
			"date": m.date,
			"text": m.text,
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
						"type": "capacity|count|rate|price|rule_ratio|duration|weight_limit|road_closure|vehicle_restriction|time_window|fund_pool|max_hours|min_staffing|requirement|deadline|other",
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
		normalized_items = []
		for item in msg.items:
			if item.type not in KNOWN_TYPES:
				item.type = "other"
			if not item.raw_quote:
				item.raw_quote = ""
			normalized_items.append(item)
		msg.items = normalized_items
	return extraction


def _try_call_and_validate(
	*,
	client: GroqClient,
	tracer: TraceLogger,
	model_name: str,
	prompt: str,
	max_output_tokens: int,
	allow_one_validation_retry: bool = True,
) -> tuple[BatchExtraction | None, str | None]:
	validation_attempts = 2 if allow_one_validation_retry else 1
	last_error: str | None = None

	for _ in range(validation_attempts):
		try:
			payload, usage, raw_output = client.call_json(
				model_name=model_name,
				system_prompt=_system_prompt(),
				user_prompt=prompt,
				max_output_tokens=max_output_tokens,
			)
			try:
				extracted = BatchExtraction.model_validate(payload)
				extracted = _normalize_types(extracted)
				tracer.add_model_call(
					model_name=model_name,
					area_tag="reading",
					input_text=prompt,
					output_text=raw_output,
					usage=usage,
				)
				return extracted, None
			except ValidationError as ve:
				tracer.add_model_call(
					model_name=model_name,
					area_tag="reading",
					input_text=prompt,
					output_text=raw_output,
					usage=usage,
					error=f"validation_error: {ve}",
				)
				last_error = str(ve)
				continue
		except ModelCallError as exc:
			tracer.add_model_call(
				model_name=model_name,
				area_tag="reading",
				input_text=prompt,
				output_text="",
				usage=TokenUsage(prompt_tokens=None, completion_tokens=None, total_tokens=None),
				error=str(exc),
			)
			last_error = str(exc)
			break

	return None, last_error


def extract_messages_with_fallback(
	*,
	messages: list[ParsedMessage],
	settings: Settings,
	tracer: TraceLogger,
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
	extracted, err_primary = _try_call_and_validate(
		client=client,
		tracer=tracer,
		model_name=settings.primary_model,
		prompt=prompt,
		max_output_tokens=settings.model_max_output_tokens,
		allow_one_validation_retry=True,
	)
	if extracted is None:
		extracted, err_fallback = _try_call_and_validate(
			client=client,
			tracer=tracer,
			model_name=settings.fallback_model,
			prompt=prompt,
			max_output_tokens=settings.model_max_output_tokens,
			allow_one_validation_retry=True,
		)
		if extracted is None:
			for msg in messages:
				unreadable.append(
					{
						"id": msg.msg_id,
						"sender": msg.sender,
						"date": msg.date,
						"reason": f"unreadable after primary+fallback: {err_primary}; {err_fallback}",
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
