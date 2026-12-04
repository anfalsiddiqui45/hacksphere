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
	area = str(item.get("area", "")).lower()
	type_name = str(item.get("type", "")).lower()
	subject = str(item.get("subject", ""))
	if area == "food" and type_name in {"rate", "price"}:
		type_name = "food_rate"
	if type_name == "count":
		words = subject.lower()
		aliases = {
			"families": ("famil", "household"),
			"people": ("people", "person", "population", "displaced", "resident"),
			"volunteers": ("volunteer", "staff"),
		}
		for canonical, tokens in aliases.items():
			if any(token in words for token in tokens):
				subject = canonical
				break
	scope = "" if type_name == "count" else str(item.get("scope", ""))
	return "|".join(
		[
			area,
			type_name,
			subject,
		scope,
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
	higher_rule_source = next(
		(row.get("id") for row in extracted_messages if _message_has_explicit_higher_rule(str(row.get("text", "")))),
		None,
	)
	if higher_rule_source is None:
		higher_rule_fact = next(
			(f for f in existing_facts if _message_has_explicit_higher_rule(str(f.get("raw_quote", "")))),
			None,
		)
		if higher_rule_fact:
			higher_rule_source = higher_rule_fact.get("source_message_id")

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
		explicit_higher = higher_rule_source is not None
		for item in row.get("items", []):
			item = dict(item)
			if isinstance(item.get("value"), str):
				item["value"] = resolve_relative_dates(item["value"], str(row.get("date", "")))
			item["source_message_id"] = msg_id
			item["source_message_hash"] = row.get("msg_hash")
			item["source_date"] = row.get("date")
			key = fact_key(item)
			previous = active_by_key.get(key)

			if previous is None:
				active_by_key[key] = item
				changed_keys.add(key)
				continue

			prev_dt = _safe_date(str(previous.get("source_date", "")))
			if str(item.get("type", "")).lower() == "count":
				try:
					prev_num = float(previous.get("value"))
					new_num = float(item.get("value"))
				except (TypeError, ValueError):
					prev_num = new_num = None
				if prev_num is not None and new_num is not None and prev_num != new_num:
					choose_new = new_num >= prev_num if explicit_higher else new_num > prev_num
					if choose_new:
						active_by_key[key] = item
						changed_keys.add(key)
						stale.append({
							"id": previous.get("source_message_id"),
							"message_hash": previous.get("source_message_hash"),
							"reason": f"count {new_num:g} selected over {prev_num:g}; higher-count rule from msg #{higher_rule_source}" if explicit_higher else f"count {new_num:g} selected as the higher value over {prev_num:g}",
							"fact_key": key,
						})
						decisions.append({
							"message_id": msg_id,
							"rule_source_message_id": higher_rule_source,
							"rule": "count_conflict_higher",
							"decision": "selected_higher",
							"details": f"{new_num:g} replaced {prev_num:g}" + (f" under the rule stated in msg #{higher_rule_source}" if explicit_higher else " because no different count rule was stated"),
						})
					else:
						stale.append({
							"id": msg_id,
							"message_hash": row.get("msg_hash"),
							"reason": f"count {new_num:g} was lower than active value {prev_num:g}; kept higher value",
							"fact_key": key,
						})
						decisions.append({
							"message_id": msg_id,
							"rule_source_message_id": higher_rule_source,
							"rule": "count_conflict_higher",
							"decision": "kept_existing_higher",
							"details": f"kept {prev_num:g} over {new_num:g} from msg #{msg_id}",
						})
					continue

			newer = False
			if msg_dt and prev_dt:
				newer = msg_dt >= prev_dt
			elif msg_dt and not prev_dt:
				newer = True

			if newer:
				stale.append(
					{
						"id": previous.get("source_message_id"),
						"message_hash": previous.get("source_message_hash"),
						"reason": (
							f"superseded by message #{msg_id} dated {row.get('date')}"
						),
						"fact_key": key,
					}
				)
				active_by_key[key] = item
				changed_keys.add(key)
				continue

			stale.append(
				{
					"id": msg_id,
					"message_hash": row.get("msg_hash"),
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
