"""Pure Python planners for six relief areas with generic constraint support."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from typing import Any


PRIORITY_ORDER = ["medical_life_saving", "food", "shelter", "comfort"]


def _to_float(value: Any, default: float = 0.0) -> float:
	if value is None:
		return default
	if isinstance(value, (int, float)):
		return float(value)
	text = str(value).strip().lower().replace(",", "")
	m = re.search(r"-?\d+(?:\.\d+)?", text)
	return float(m.group(0)) if m else default


def _find_facts(
	facts: list[dict[str, Any]],
	*,
	area: str | None = None,
	type_name: str | None = None,
) -> list[dict[str, Any]]:
	rows = facts
	if area is not None:
		rows = [f for f in rows if str(f.get("area", "")).lower() == area.lower()]
	if type_name is not None:
		rows = [f for f in rows if str(f.get("type", "")).lower() == type_name.lower()]
	return rows


def _extract_pool_amounts(facts: list[dict[str, Any]]) -> dict[str, float]:
	pools = {"food": 0.0, "medical": 0.0, "shelter_transport": 0.0}
	for f in facts:
		if str(f.get("type", "")).lower() != "fund_pool":
			continue
		scope = str(f.get("scope") or f.get("subject") or "").lower()
		amount = _to_float(f.get("value"))
		if "food" in scope:
			pools["food"] += amount
		elif "medical" in scope:
			pools["medical"] += amount
		elif "shelter" in scope or "transport" in scope or scope in {"core", "general", "shelter_transport"}:
			pools["shelter_transport"] += amount
		else:
			# Unknown restricted scopes get their own pool and are never reassigned.
			pool_name = re.sub(r"[^a-z0-9_]+", "_", scope).strip("_") or "unclassified"
			pools[pool_name] = pools.get(pool_name, 0.0) + amount
	return pools


def plan_shelter(facts: list[dict[str, Any]]) -> dict[str, Any]:
	capacities = _find_facts(facts, area="shelter", type_name="capacity")
	population_facts = [
		f
		for f in facts
		if str(f.get("type", "")).lower() == "count"
		and any(tok in str(f.get("subject", "")).lower() for tok in ["people", "person", "population", "displaced"])
	]
	total_people = max([_to_float(f.get("value")) for f in population_facts] or [0.0])

	ratio_facts = [f for f in facts if str(f.get("area", "")).lower() == "shelter" and str(f.get("type", "")).lower() in {"ratio", "rule_ratio"}]
	wc_ratio = 0.0
	for f in ratio_facts:
		sub = str(f.get("subject", "")).lower()
		if "women" in sub or "children" in sub:
			v = _to_float(f.get("value"), wc_ratio)
			if v > 1:
				v = v / 100.0
			wc_ratio = max(0.0, min(1.0, v))

	camps = []
	remaining = total_people
	for f in capacities:
		cap = int(_to_float(f.get("value")))
		camp_name = str(f.get("subject", "camp")).strip() or "camp"
		allocated = int(min(remaining, cap))
		wc_section = math.ceil(allocated * wc_ratio)
		camps.append(
			{
				"camp": camp_name,
				"capacity": cap,
				"allocated": allocated,
				"women_children_section": wc_section,
			}
		)
		remaining -= allocated

	return {
		"total_people": int(total_people),
		"women_children_ratio": wc_ratio,
		"camps": camps,
		"overflow_people": int(max(0, remaining)),
	}


def plan_food(facts: list[dict[str, Any],], days: int = 5) -> dict[str, Any]:
	family_count = 0.0
	people_per_family = 0.0
	ration_kg_per_person_day = 0.0
	rate_per_kg = 0.0

	for f in facts:
		area = str(f.get("area", "")).lower()
		t = str(f.get("type", "")).lower()
		subject = str(f.get("subject", "")).lower()
		val = _to_float(f.get("value"))
		if t == "count" and ("family" in subject or "families" in subject):
			family_count = max(family_count, val)
		if t in {"ratio", "rule_ratio", "rate"} and "people" in subject and "family" in subject:
			people_per_family = val or people_per_family
		if area == "food" and t in {"rate", "requirement"} and ("kg" in str(f.get("unit", "")).lower() or "ration" in subject):
			ration_kg_per_person_day = val or ration_kg_per_person_day
		if area == "food" and t in {"price", "rate"}:
			rate_per_kg = val

	total_people = family_count * people_per_family
	need_kg = total_people * ration_kg_per_person_day * days
	cost = need_kg * rate_per_kg

	return {
		"days": days,
		"families": int(family_count),
		"people_per_family": people_per_family,
		"ration_kg_per_person_day": ration_kg_per_person_day,
		"need_kg": need_kg,
		"rate_per_kg": rate_per_kg,
		"cost": cost,
		"fund_pool": "food",
		"unresolved": [
			label for missing, label in [
				(not family_count, "family count"),
				(not people_per_family, "people per family ratio"),
				(not ration_kg_per_person_day, "ration kg per person per day"),
				(not rate_per_kg, "food price rate"),
			] if missing
		],
	}


def plan_medical(facts: list[dict[str, Any]], days: int = 5) -> dict[str, Any]:
	items = []
	total_cost = 0.0
	doctor_windows = []
	unresolved: list[str] = []

	count_facts = _find_facts(facts, area="medical", type_name="count")
	price_facts = _find_facts(facts, area="medical", type_name="price")
	weight_rates = [f for f in _find_facts(facts, area="medical", type_name="rate") if "kg/" in str(f.get("unit", "")).lower()]
	price_by_subject = {str(f.get("subject", "")).lower(): _to_float(f.get("value")) for f in price_facts}

	for c in count_facts:
		subject = str(c.get("subject", "")).strip()
		qty = _to_float(c.get("value"))
		unit = str(c.get("unit") or "unit")
		unit_price = 0.0
		for k, v in price_by_subject.items():
			if subject.lower() in k or k in subject.lower():
				unit_price = v
				break
		line_cost = qty * unit_price
		if not unit_price:
			unresolved.append(f"medical unit price missing for {subject}")
		total_cost += line_cost
		weight_rate = next(
			(_to_float(f.get("value")) for f in weight_rates if subject.lower() in str(f.get("subject", "")).lower()),
			None,
		)
		transport_kg = qty if unit.lower() in {"kg", "kilogram", "kilograms"} else (qty * weight_rate if weight_rate is not None else None)
		items.append(
			{
				"item": subject,
				"quantity": qty,
				"unit": unit,
				"unit_price": unit_price,
				"line_cost": line_cost,
				"transport_kg": transport_kg,
				"cold_chain": any(token in (subject + " " + str(c.get("raw_quote", ""))).lower() for token in ["cold", "vaccine", "refrigerat", "ice box"]),
			}
		)

	for w in _find_facts(facts, area="medical", type_name="time_window"):
		doctor_windows.append({"subject": w.get("subject"), "window": w.get("value")})
	if not doctor_windows:
		unresolved.append("doctor availability window missing")

	return {
		"days": days,
		"items": items,
		"cost": total_cost,
		"doctor_windows": doctor_windows,
		"fund_pool": "medical",
		"unresolved": unresolved,
	}


def plan_transport(facts: list[dict[str, Any]], food_plan: dict[str, Any], medical_plan: dict[str, Any]) -> dict[str, Any]:
	vehicles: dict[str, dict[str, Any]] = {}
	closures = set()
	restrictions: dict[str, str] = {}
	unresolved: list[str] = []

	for f in facts:
		if str(f.get("area", "")).lower() != "transport":
			continue
		t = str(f.get("type", "")).lower()
		subject = str(f.get("subject", "")).strip() or "vehicle"
		if t == "weight_limit":
			vehicles.setdefault(subject, {"name": subject, "capacity": 0.0, "trip_cost": 0.0, "generator": False})
			vehicles[subject]["capacity"] = max(vehicles[subject]["capacity"], _to_float(f.get("value")))
		elif t in {"price", "rate"}:
			vehicles.setdefault(subject, {"name": subject, "capacity": 0.0, "trip_cost": 0.0, "generator": False})
			vehicles[subject]["trip_cost"] = max(vehicles[subject]["trip_cost"], _to_float(f.get("value")))
		elif t == "road_closure":
			scope = str(f.get("scope") or f.get("subject") or "").lower()
			closures.add(scope)
		elif t == "vehicle_restriction":
			scope = str(f.get("scope") or "").lower()
			restrictions[scope] = str(f.get("value") or subject)
		elif t == "requirement":
			if "generator" in str(f.get("value", "")).lower() or "generator" in str(f.get("raw_quote", "")).lower():
				vehicles.setdefault(subject, {"name": subject, "capacity": 0.0, "trip_cost": 0.0, "generator": False})
				vehicles[subject]["generator"] = True

	cargo = [
		{"name": "food", "kg": _to_float(food_plan.get("need_kg")), "cold_chain": False, "destination": "all_camps"},
	]
	for item in medical_plan.get("items", []):
		kg = item.get("transport_kg")
		if kg is None:
			unresolved.append(f"UNRESOLVED: weight not provided for medical cargo {item.get('item')}; cannot check vehicle capacity")
			continue
		cargo.append(
			{
				"name": f"medical:{item.get('item')}",
				"kg": _to_float(kg),
				"cold_chain": bool(item.get("cold_chain")),
				"destination": "medical_camp",
			}
		)

	vlist = list(vehicles.values())
	assignments = []
	total_cost = 0.0
	if not vlist:
		unresolved.append("UNRESOLVED: no transport vehicle capacity provided")
	if closures:
		unresolved.append(
			"UNRESOLVED: closed road(s) " + ", ".join(sorted(closures))
			+ " cannot be route-checked because route-to-destination facts are missing"
		)

	for load in cargo:
		if any(str(load.get("destination", "")).lower() == c or c in str(load.get("destination", "")).lower() for c in closures):
			unresolved.append(
				f"UNRESOLVED: road closed for {load['destination']} conflicts with delivery need {load['name']}"
			)
			continue

		chosen = None
		for v in vlist:
			if load["cold_chain"] and not v.get("generator"):
				continue
			destination = str(load.get("destination", "")).lower()
			allowed = next((value for scope, value in restrictions.items() if scope == "all" or scope in destination), None)
			if allowed and str(v.get("name", "")).lower() not in allowed.lower():
				continue
			if v.get("capacity", 0.0) <= 0:
				continue
			chosen = v
			break

		if chosen is None:
			unresolved.append(
				f"UNRESOLVED: no vehicle satisfies capacity, restriction, and cold-chain rules for {load['name']}"
			)
			continue

		trips = int(math.ceil(load["kg"] / chosen["capacity"])) if chosen["capacity"] > 0 else 0
		trip_cost = chosen.get("trip_cost", 0.0)
		line_cost = trips * trip_cost
		total_cost += line_cost
		assignments.append(
			{
				"cargo": load["name"],
				"vehicle": chosen["name"],
				"kg": load["kg"],
				"capacity": chosen["capacity"],
				"trips": trips,
				"cold_chain": load["cold_chain"],
				"generator": bool(chosen.get("generator")),
				"trip_cost": trip_cost,
				"cost": line_cost,
			}
		)

	return {
		"assignments": assignments,
		"closures": sorted(closures),
		"vehicle_restrictions": restrictions,
		"cost": total_cost,
		"fund_pool": "shelter_transport",
		"unresolved": unresolved,
	}


def plan_budget(
	facts: list[dict[str, Any]],
	shelter_plan: dict[str, Any],
	food_plan: dict[str, Any],
	medical_plan: dict[str, Any],
	transport_plan: dict[str, Any],
) -> dict[str, Any]:
	pools = _extract_pool_amounts(facts)

	spend = {
		"food": _to_float(food_plan.get("cost")),
		"medical": _to_float(medical_plan.get("cost")),
		"shelter_transport": _to_float(transport_plan.get("cost")),
	}
	# Shelter direct spending can be added from shelter price/rate constraints.
	for f in _find_facts(facts, area="shelter"):
		if str(f.get("type", "")).lower() in {"price", "rate"}:
			spend["shelter_transport"] += _to_float(f.get("value"))

	budget = {}
	for pool, amount in pools.items():
		used = spend.get(pool, 0.0)
		budget[pool] = {
			"pool": amount,
			"spend": used,
			"remaining": amount - used,
			"shortfall": max(0.0, used - amount),
		}

	return {
		"pools": budget,
		"priority_rule": (
			"life-saving medical first, then food, then shelter/bedding, then comfort; "
			"never cross restricted fund pools"
		),
	}


def plan_shifts(facts: list[dict[str, Any]], shelter_plan: dict[str, Any], medical_plan: dict[str, Any]) -> dict[str, Any]:
	volunteers = int(
		max(
			[_to_float(f.get("value")) for f in _find_facts(facts, area="shifts", type_name="count")]
			or [0]
		)
	)
	shift_len = max(
		[_to_float(f.get("value")) for f in _find_facts(facts, area="shifts", type_name="duration")]
		or [0.0]
	)
	max_hours = max(
		[_to_float(f.get("value")) for f in _find_facts(facts, area="shifts", type_name="max_hours")]
		or [0.0]
	)
	min_staff = int(
		max(
			[_to_float(f.get("value")) for f in _find_facts(facts, area="shifts", type_name="min_staffing")]
			or [0]
		)
	)

	camp_count = max(1, len(shelter_plan.get("camps", [])))
	required_per_shift = camp_count * min_staff
	shifts_per_day = int(max_hours // shift_len) if shift_len > 0 else 0
	day_required = required_per_shift * shifts_per_day

	days = []
	infeasible = []
	for day in range(1, 6):
		available_slots = volunteers * shifts_per_day
		if not volunteers or not shift_len or not max_hours or not min_staff:
			infeasible.append("missing volunteer count, shift length, max hours, or minimum staffing constraint")
		if available_slots < day_required:
			infeasible.append(
				f"day {day}: requires {day_required} volunteer slots but only {available_slots} available"
			)
		assignments = []
		cursor = day % max(1, volunteers)
		for shift in range(1, shifts_per_day + 1):
			assigned_ids = []
			for _ in range(required_per_shift):
				assigned_ids.append((cursor % max(1, volunteers)) + 1)
				cursor += 1
			assignments.append({"shift": shift, "volunteer_ids": assigned_ids})
		days.append({"day": day, "assignments": assignments})

	return {
		"volunteers": volunteers,
		"shift_length_hours": shift_len,
		"max_hours_per_day": max_hours,
		"min_staffing_per_camp_per_shift": min_staff,
		"doctor_windows": medical_plan.get("doctor_windows", []),
		"schedule": days,
		"infeasible": infeasible,
	}


def build_plan(facts: list[dict[str, Any]], areas_to_recompute: list[str], previous_plan: dict[str, Any]) -> dict[str, Any]:
	"""Recompute only impacted areas and keep others from previous plan."""
	plan = dict(previous_plan)

	shelter_plan = plan.get("shelter", {})
	food_plan = plan.get("food", {})
	medical_plan = plan.get("medical", {})
	transport_plan = plan.get("transport", {})
	budget_plan = plan.get("budget", {})
	shifts_plan = plan.get("shifts", {})

	if "shelter" in areas_to_recompute:
		shelter_plan = plan_shelter(facts)
		plan["shelter"] = shelter_plan
	if "food" in areas_to_recompute:
		food_plan = plan_food(facts)
		plan["food"] = food_plan
	if "medical" in areas_to_recompute:
		medical_plan = plan_medical(facts)
		plan["medical"] = medical_plan
	if "transport" in areas_to_recompute:
		transport_plan = plan_transport(facts, food_plan, medical_plan)
		plan["transport"] = transport_plan
	if "budget" in areas_to_recompute:
		budget_plan = plan_budget(facts, shelter_plan, food_plan, medical_plan, transport_plan)
		plan["budget"] = budget_plan
	if "shifts" in areas_to_recompute:
		shifts_plan = plan_shifts(facts, shelter_plan, medical_plan)
		plan["shifts"] = shifts_plan

	plan["meta"] = {
		"priority_order": PRIORITY_ORDER,
		"areas_recomputed": areas_to_recompute,
		"unmodeled_constraints": [
			{"source_message_id": f.get("source_message_id"), "type": f.get("type"), "area": f.get("area"), "raw_quote": f.get("raw_quote")}
			for f in facts if str(f.get("type", "")).lower() == "other"
		],
	}
	return plan
