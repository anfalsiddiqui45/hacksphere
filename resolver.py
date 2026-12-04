"""Resolve stale, conflicting, and irrelevant extracted message records."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any


def _safe_date(value: str) -> datetime | None:
	for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
		try:
			return datetime.strptime(value, fmt)
		except ValueError:
			continue
	return None


def resolve_relative_dates(date_text: str, message_date: str) -> str:
	base = _safe_date(message_date)
	if base is None:
		return date_text

	raw = date_text.lower().strip()
	if raw in {"tomorrow", "from tomorrow", "kal", "kal se"}:
		return (base + timedelta(days=1)).strftime("%Y-%m-%d")
	if raw in {"today", "aaj"}:
		return base.strftime("%Y-%m-%d")
	return date_text


def fact_key(item: dict[str, Any]) -> str:
	return "|".join(
		[
			str(item.get("area", "")),
			str(item.get("type", "")),
			str(item.get("subject", "")),
			str(item.get("scope", "")),
		]
	)


def _message_has_explicit_higher_rule(message_text: str) -> bool:
	text = message_text.lower()
	patterns = [
		r"higher",
		r"plan on the higher",
		r"bara(?:i|y)?\s+wali\s+ginti",
		r"ziyada\s+wali\s+ginti",
	]
	return any(re.search(p, text) for p in patterns)


def resolve_records(
	extracted_messages: list[dict[str, Any]],
	existing_facts: list[dict[str, Any]],
) -> dict[str, Any]:
	"""Merge newly extracted rows with existing facts and classify stale/conflicts."""
	active_by_key: dict[str, dict[str, Any]] = {fact_key(f): dict(f) for f in existing_facts}
	stale: list[dict[str, Any]] = []
	irrelevant: list[dict[str, Any]] = []
	decisions: list[dict[str, Any]] = []
	changed_keys: set[str] = set()

	for row in extracted_messages:
		msg_id = row.get("id")
		if row.get("kind") == "irrelevant":
			reason = row.get("reason") or "marked irrelevant by reader"
			irrelevant.append({"id": msg_id, "reason": reason})
			decisions.append(
				{
					"message_id": msg_id,
					"rule": "irrelevant_filter",
					"decision": "ignored",
					"details": reason,
				}
			)
			continue

		msg_dt = _safe_date(str(row.get("date", "")))
		msg_text = str(row.get("text", ""))
		explicit_higher = _message_has_explicit_higher_rule(msg_text)
		for item in row.get("items", []):
			item = dict(item)
			if isinstance(item.get("value"), str):
				item["value"] = resolve_relative_dates(item["value"], str(row.get("date", "")))
			item["source_message_id"] = msg_id
			item["source_date"] = row.get("date")
			key = fact_key(item)
			previous = active_by_key.get(key)

			if previous is None:
				active_by_key[key] = item
				changed_keys.add(key)
				continue

			prev_dt = _safe_date(str(previous.get("source_date", "")))
			newer = False
			if msg_dt and prev_dt:
				newer = msg_dt >= prev_dt
			elif msg_dt and not prev_dt:
				newer = True

			if newer:
				stale.append(
					{
						"id": previous.get("source_message_id"),
						"reason": (
							f"superseded by message #{msg_id} dated {row.get('date')}"
						),
						"fact_key": key,
					}
				)
				active_by_key[key] = item
				changed_keys.add(key)
				continue

			if item.get("type") == "count":
				prev_value = previous.get("value")
				new_value = item.get("value")
				try:
					prev_num = float(prev_value)
					new_num = float(new_value)
					choose_new = explicit_higher and new_num >= prev_num
					if not explicit_higher:
						choose_new = new_num > prev_num
					if choose_new:
						active_by_key[key] = item
						changed_keys.add(key)
						decisions.append(
							{
								"message_id": msg_id,
								"rule": "count_conflict_higher",
								"decision": "selected_higher",
								"details": f"{new_num} replaced {prev_num}",
							}
						)
					else:
						stale.append(
							{
								"id": msg_id,
								"reason": (
									"count conflict; kept higher value from existing record"
								),
								"fact_key": key,
							}
						)
				except (TypeError, ValueError):
					stale.append(
						{
							"id": msg_id,
							"reason": "non-numeric conflict on count; kept existing",
							"fact_key": key,
						}
					)
			else:
				stale.append(
					{
						"id": msg_id,
						"reason": "older than active fact; kept latest",
						"fact_key": key,
					}
				)

	return {
		"facts": list(active_by_key.values()),
		"stale": stale,
		"irrelevant": irrelevant,
		"decisions": decisions,
		"changed_keys": sorted(changed_keys),
	}
