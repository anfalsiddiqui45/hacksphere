from __future__ import annotations

from pathlib import Path

from parse import parse_messages_file
from planner import build_plan
from resolver import resolve_records
from router import impacted_areas
from validator import evaluate_new_message


def _load_rows_from_messages(file_path: Path) -> list[dict]:
    messages = parse_messages_file(file_path)
    rows = []
    for m in messages:
        items = []
        for line in m.text.splitlines():
            line = line.strip()
            if not line.startswith("FACT "):
                continue
            payload = line[len("FACT "):]
            parts = payload.split()
            kv = {}
            for token in parts:
                if "=" not in token:
                    continue
                k, v = token.split("=", 1)
                kv[k] = v
            items.append(
                {
                    "area": kv.get("area", "other"),
                    "type": kv.get("type", "other"),
                    "subject": kv.get("subject", "unknown"),
                    "op": kv.get("op", "set"),
                    "value": kv.get("value"),
                    "unit": kv.get("unit"),
                    "scope": kv.get("scope"),
                    "raw_quote": kv.get("raw", line),
                }
            )
        rows.append(
            {
                "id": m.msg_id,
                "kind": "fact",
                "sender": m.sender,
                "date": m.date,
                "items": items,
                "text": m.text,
            }
        )
    return rows


def _build_base_plan(data_dir: Path):
    rows = _load_rows_from_messages(data_dir / "sample_pack.txt")
    resolved = resolve_records(rows, [])
    areas = impacted_areas(resolved["changed_keys"], full_recompute=True)
    plan = build_plan(resolved["facts"], areas, {})
    return resolved["facts"], plan


def test_capacity_and_pool_invariants():
    data_dir = Path(__file__).parent / "data"
    facts, plan = _build_base_plan(data_dir)

    camps = plan["shelter"].get("camps", [])
    for camp in camps:
        assert camp["allocated"] <= camp["capacity"]

    pools = plan["budget"]["pools"]
    assert "food" in pools and "medical" in pools and "shelter_transport" in pools
    assert pools["food"]["spend"] >= 0
    assert pools["medical"]["spend"] >= 0
    assert pools["shelter_transport"]["spend"] >= 0


def test_transport_and_cold_chain_invariants():
    data_dir = Path(__file__).parent / "data"
    _, plan = _build_base_plan(data_dir)

    assignments = plan["transport"].get("assignments", [])
    for row in assignments:
        assert row["trips"] >= 0
        assert row["capacity"] > 0
        assert row["kg"] <= row["capacity"] * max(1, row["trips"])


def test_doctor_hours_present_in_shifts():
    data_dir = Path(__file__).parent / "data"
    _, plan = _build_base_plan(data_dir)

    doctor_windows = plan["shifts"].get("doctor_windows", [])
    assert doctor_windows, "doctor hours must be present in shifts schedule"


def test_wrong_message_is_rejected_with_specific_rule():
    data_dir = Path(__file__).parent / "data"
    base_facts, base_plan = _build_base_plan(data_dir)

    change_rows = _load_rows_from_messages(data_dir / "change_message.txt")
    resolved_change = resolve_records(change_rows, base_facts)
    areas_change = impacted_areas(resolved_change["changed_keys"], full_recompute=False)
    changed_plan = build_plan(resolved_change["facts"], areas_change, base_plan)

    wrong_row = _load_rows_from_messages(data_dir / "wrong_message.txt")[0]
    resolved_wrong = resolve_records([wrong_row], resolved_change["facts"])
    areas_wrong = impacted_areas(resolved_wrong["changed_keys"], full_recompute=False)
    candidate = build_plan(resolved_wrong["facts"], areas_wrong, changed_plan)

    verdict = evaluate_new_message(
        new_message=wrong_row,
        candidate_plan=candidate,
        previous_plan=changed_plan,
        facts=resolved_wrong["facts"],
    )

    assert verdict["accepted"] is False
    assert "max vehicle capacity" in verdict["reason"].lower()


def test_new_constraint_types_do_not_crash():
    data_dir = Path(__file__).parent / "data"
    facts, plan = _build_base_plan(data_dir)

    for name in ["new_constraint_fuel.txt", "new_constraint_curfew.txt", "new_constraint_fund.txt"]:
        rows = _load_rows_from_messages(data_dir / name)
        resolved = resolve_records(rows, facts)
        areas = impacted_areas(resolved["changed_keys"], full_recompute=False)
        plan = build_plan(resolved["facts"], areas, plan)
        facts = resolved["facts"]

    assert isinstance(plan, dict)
    assert "budget" in plan
