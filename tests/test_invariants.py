from __future__ import annotations

from pathlib import Path

from parse import parse_messages_file
from planner import build_plan
from resolver import resolve_records
from router import impacted_areas
from validator import evaluate_new_message
from state import StateStore, mark_messages_processed, select_unprocessed_messages
from report import write_report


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
    cold_assignments = [row for row in assignments if row["cold_chain"]]
    assert cold_assignments
    assert all(row["generator"] for row in cold_assignments)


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


def test_update_selects_new_messages_and_merges_saved_facts(tmp_path: Path):
    data_dir = Path(__file__).parent / "data"
    initial_messages = parse_messages_file(data_dir / "sample_pack.txt")
    updated_messages = parse_messages_file(data_dir / "sample_plus_change.txt")
    state_store = StateStore(tmp_path / "state.json")
    state = state_store.load()
    base_rows = _load_rows_from_messages(data_dir / "sample_pack.txt")
    state["facts"] = [item for row in base_rows for item in row["items"]]
    mark_messages_processed(state, initial_messages)
    state_store.save(state)

    loaded = state_store.load()
    new_messages = select_unprocessed_messages(
        updated_messages, set(loaded.get("processed_hashes", []))
    )
    assert [message.msg_id for message in new_messages] == ["M4"]

    update_rows = _load_rows_from_messages(data_dir / "change_message.txt")
    loaded["facts"].extend(item for row in update_rows for item in row["items"])
    mark_messages_processed(loaded, new_messages)
    state_store.save(loaded)

    merged = state_store.load()
    subjects = {fact["subject"] for fact in merged["facts"]}
    assert "Camp_A" in subjects
    assert "families" in subjects
    assert "displaced_people" in subjects


def test_trace_ends_with_this_runs_token_total():
    from trace import TraceLogger

    trace = TraceLogger()
    trace.add_decision(message_id="msg", rule="example", decision="kept", details="sample")
    assert trace.to_text().rstrip().endswith(
        "TOTAL TOKENS (this run)\ntokens: prompt=0, completion=0, total=0"
    )


def test_html_report_has_all_tabs_and_embedded_assets(tmp_path: Path):
    report_path = tmp_path / "report.html"
    write_report(
        path=str(report_path), plan={}, trace_dict={"calls": [], "totals": {}},
        rejected=[], stale=[], irrelevant=[], decisions=[],
    )
    report = report_path.read_text(encoding="utf-8")
    for tab in ["Overview", "Shelter", "Food", "Transport", "Medical", "Budget", "Shifts", "Trace", "Messages", "Decisions"]:
        assert f'data-target="tab-{tab.lower()}"' in report
    assert "<script>" in report and "<style>" in report
    assert "https://" not in report
