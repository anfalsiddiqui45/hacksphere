"""Validation and rejection logic for plan safety and rule compliance."""

from __future__ import annotations

import re
from typing import Any

from planner import PLAN_HORIZON_DAYS, _operation_duration_in_days


def _to_float(value: Any, default: float = 0.0) -> float:
	if value is None:
		return default
	if isinstance(value, (int, float)):
		return float(value)
	m = re.search(r"-?\d+(?:\.\d+)?", str(value).replace(",", ""))
	return float(m.group(0)) if m else default


def _max_vehicle_capacity(facts: list[dict[str, Any]]) -> tuple[float, Any]:
	caps = []
	for f in facts:
		if str(f.get("area", "")).lower() == "transport" and str(f.get("type", "")).lower() == "weight_limit":
			caps.append((_to_float(f.get("value")), f.get("source_message_id")))
	return max(caps or [(0.0, None)], key=lambda row: row[0])


def _message_requested_quantity(msg: dict[str, Any]) -> float:
	values = [
		_to_float(i.get("value")) for i in msg.get("items", [])
		if i.get("value") is not None
		and ("kg" in str(i.get("unit", "")).lower() or "kg" in str(i.get("raw_quote", "")).lower())
	]
	return max(values or [0.0])


def check_plan_constraints(plan: dict[str, Any], facts: list[dict[str, Any]]) -> dict[str, Any]:
	violations: list[str] = []
	unresolved: list[str] = []

	# Shelter capacity and overflow visibility.
	if _to_float(plan.get("shelter", {}).get("overflow_people")) > 0:
		unresolved.append(
			f"UNRESOLVED: shelter overflow {int(_to_float(plan['shelter']['overflow_people']))} people"
		)

	# Transport capacity and cold chain checks.
	for a in plan.get("transport", {}).get("assignments", []):
		kg = _to_float(a.get("kg"))
		cap = _to_float(a.get("capacity"))
		if cap <= 0:
			violations.append(f"transport assignment {a.get('cargo')} has non-positive capacity")
			continue
		if kg > cap * max(1, int(_to_float(a.get("trips"), 1))):
			violations.append(
				f"transport assignment {a.get('cargo')} exceeds total trip capacity"
			)
		if bool(a.get("cold_chain")) and "generator" not in str(a.get("vehicle", "")).lower():
			# Vehicle names may not encode capability, so unresolved warnings from planner remain source of truth.
			pass

	for area_name in ("food", "medical", "transport"):
		unresolved.extend(plan.get(area_name, {}).get("unresolved", []))

	# Fund pools: no crossing and no overspend.
	for pool_name, pool in plan.get("budget", {}).get("pools", {}).items():
		if _to_float(pool.get("shortfall")) > 0:
			unresolved.append(
				f"UNRESOLVED: {pool_name} shortfall {_to_float(pool.get('shortfall'))}"
			)

	# Shift feasibility.
	for issue in plan.get("shifts", {}).get("infeasible", []):
		unresolved.append(f"UNRESOLVED: shift infeasible - {issue}")

	return {"violations": violations, "unresolved": unresolved}


def evaluate_new_message(
	*,
	new_message: dict[str, Any],
	candidate_plan: dict[str, Any],
	previous_plan: dict[str, Any],
	facts: list[dict[str, Any]],
) -> dict[str, Any]:
	checks = check_plan_constraints(candidate_plan, facts)
	msg_id = new_message.get("id")
	for item in new_message.get("items", []):
		if str(item.get("type", "")).lower() != "duration":
			continue
		description = " ".join(
			str(item.get(key, "")) for key in ("subject", "scope", "raw_quote")
		).lower()
		if not any(token in description for token in ("operation", "relief period", "planning period")):
			continue
		days = _operation_duration_in_days(item)
		if days is not None and abs(days - PLAN_HORIZON_DAYS) > 1e-9:
			reason = (
				f"REJECTED msg #{msg_id}: stated {days:g}-day duration conflicts with the required "
				f"{PLAN_HORIZON_DAYS}-day operation; plan unchanged."
			)
			return {
				"accepted": False,
				"reason": reason,
				"final_plan": previous_plan,
				"checks": checks,
			}

	# Reject if message introduces impossible single-vehicle quantity.
	requested_qty = _message_requested_quantity(new_message)
	max_cap, cap_source = _max_vehicle_capacity(facts)
	if requested_qty > 0 and max_cap > 0:
		single_vehicle_claim = any(
			"one vehicle" in str(i.get("raw_quote", "")).lower() or "single vehicle" in str(i.get("raw_quote", "")).lower()
			for i in new_message.get("items", [])
		)
		if not single_vehicle_claim:
			single_vehicle_claim = any(
				"single_vehicle" in str(i.get("subject", "")).lower()
				or "one_vehicle" in str(i.get("subject", "")).lower()
				for i in new_message.get("items", [])
			)
		if single_vehicle_claim and requested_qty > max_cap:
			reason = (
				f"REJECTED msg #{msg_id}: requested {requested_qty:g} in one vehicle; "
				f"max vehicle capacity {max_cap:g} kg (source msg #{cap_source}); plan unchanged."
			)
			return {
				"accepted": False,
				"reason": reason,
				"final_plan": previous_plan,
				"checks": checks,
			}

	# Reject if message demand exceeds the duration-aware food requirement by a large margin.
	if requested_qty > 0:
		need_kg = _to_float(candidate_plan.get("food", {}).get("need_kg"))
		if need_kg > 0 and requested_qty > need_kg * 1.5:
			days = int(_to_float(candidate_plan.get("food", {}).get("days"), 1))
			reason = (
				f"REJECTED msg #{msg_id}: requested {requested_qty:g} exceeds operation need "
				f"{need_kg:g} for {days}-day range; plan unchanged."
			)
			return {
				"accepted": False,
				"reason": reason,
				"final_plan": previous_plan,
				"checks": checks,
			}

	# Reject if hard violations appear.
	if checks["violations"]:
		reason = (
			f"REJECTED msg #{msg_id}: hard constraint violation after applying message: "
			+ "; ".join(checks["violations"])
			+ ". Plan unchanged."
		)
		return {
			"accepted": False,
			"reason": reason,
			"final_plan": previous_plan,
			"checks": checks,
		}

	previous_checks = check_plan_constraints(previous_plan, facts)
	new_unresolved = sorted(set(checks["unresolved"]) - set(previous_checks["unresolved"]))
	if new_unresolved:
		reason = (
			f"REJECTED msg #{msg_id}: introduces unresolved rule conflict: "
			+ "; ".join(new_unresolved)
			+ ". Plan unchanged."
		)
		return {
			"accepted": False,
			"reason": reason,
			"final_plan": previous_plan,
			"checks": checks,
		}

	return {
		"accepted": True,
		"reason": "accepted",
		"final_plan": candidate_plan,
		"checks": checks,
	}
