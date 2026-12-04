from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from parse import parse_message_text, parse_messages_file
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


def test_higher_count_rule_can_come_from_another_message():
    data_dir = Path(__file__).parent / "data"
    rows = _load_rows_from_messages(data_dir / "higher_count_rule.txt")
    resolved = resolve_records(rows, [])
    family_count = next(
        fact for fact in resolved["facts"]
        if fact.get("subject") == "families"
    )
    decision = next(
        item for item in resolved["decisions"]
        if item.get("rule") == "count_conflict_higher"
    )
    assert family_count["value"] == "112"
    assert decision["message_id"] == "11"
    assert decision["rule_source_message_id"] == "2"


def test_operation_plan_keeps_required_five_day_horizon():
    facts = [
        {"area": "shelter", "type": "duration", "subject": "operation", "value": "9", "unit": "days"},
        {"area": "shelter", "type": "count", "subject": "families", "value": "10", "unit": "families"},
        {"area": "shelter", "type": "ratio", "subject": "people per family", "value": "4", "unit": "people", "scope": "family"},
        {"area": "food", "type": "rate", "subject": "family ration", "value": "2", "unit": "kg per family per day"},
    ]
    food = build_plan(facts, ["food"], {}).get("food", {})
    assert food["days"] == 5
    assert food["need_kg"] == 100


def test_default_plan_horizon_is_five_days_when_pack_omits_duration():
    facts = [
        {"area": "shelter", "type": "count", "subject": "families", "value": "10", "unit": "families"},
        {"area": "shelter", "type": "ratio", "subject": "people per family", "value": "4", "unit": "people", "scope": "family"},
        {"area": "food", "type": "rate", "subject": "family ration", "value": "2", "unit": "kg per family per day"},
    ]
    food = build_plan(facts, ["food"], {}).get("food", {})
    assert food["days"] == 5
    assert food["need_kg"] == 100


def test_update_conflicting_with_five_day_horizon_is_rejected_with_reason():
    row = {
        "id": "new-duration",
        "items": [{
            "area": "shelter", "type": "duration", "subject": "operation",
            "value": "9", "unit": "days", "raw_quote": "operation runs 9 days",
        }],
    }
    verdict = evaluate_new_message(
        new_message=row, candidate_plan={}, previous_plan={}, facts=[]
    )
    assert verdict["accepted"] is False
    assert "required 5-day operation" in verdict["reason"]


def test_family_count_aliases_conflict_across_differently_worded_subjects():
    rows = [
        {"id": "a", "kind": "fact", "date": "2026-12-01", "items": [
            {"area": "shelter", "type": "count", "subject": "official household count", "value": "40"},
        ]},
        {"id": "b", "kind": "fact", "date": "2026-12-02", "items": [
            {"area": "shelter", "type": "count", "subject": "families displaced", "value": "52"},
        ]},
    ]
    resolved = resolve_records(rows, [])
    family_counts = [f for f in resolved["facts"] if f.get("type") == "count"]
    assert len(family_counts) == 1
    assert family_counts[0]["value"] == "52"


def test_fact_conflict_reason_is_in_printed_trace():
    from run import _record_fact_conflicts
    from trace import TraceLogger

    tracer = TraceLogger()
    decisions = []
    _record_fact_conflicts(
        tracer,
        decisions,
        [{"id": "old-count", "reason": "kept 52 over 40 under the higher-count rule from msg #2"}],
    )
    printed = tracer.to_text()
    assert "fact_conflict_resolution" in printed
    assert "higher-count rule from msg #2" in printed
    assert decisions[0]["decision"] == "superseded"


def test_reader_normalizes_fund_vehicle_and_shelter_requirement_types():
    from reader import BatchExtraction, _normalize_types

    data_dir = Path(__file__).parent / "data"
    rows = _load_rows_from_messages(data_dir / "normalized_model_types.txt")
    extraction = BatchExtraction.model_validate({
        "messages": [{
            "id": row["id"], "kind": "fact", "sender": row["sender"],
            "date": row["date"], "items": row["items"],
        } for row in rows]
    })
    normalized = _normalize_types(extraction).messages[0].items

    commitment = next(item for item in normalized if item.subject == "food_commitment")
    release = next(item for item in normalized if item.subject == "food_release_1")
    vehicle = next(item for item in normalized if item.subject == "pickup")
    section = next(item for item in normalized if item.subject == "women_children_section")
    assert (commitment.type, commitment.area, commitment.scope) == ("fund_pool", "budget", "food")
    assert (release.type, release.scope) == ("fund_release", "food")
    assert vehicle.type == "weight_limit"
    assert section.type == "ratio"


def test_family_ration_and_shelter_capacity_are_calculated_from_facts():
    rows = _load_rows_from_messages(Path(__file__).parent / "data" / "family_shelter_plan.txt")
    resolved = resolve_records(rows, [])
    plan = build_plan(resolved["facts"], impacted_areas(resolved["changed_keys"], True), {})

    assert plan["shelter"]["total_people"] == 560
    assert plan["shelter"]["camps"][0]["women_children_section"] == 175
    assert plan["food"]["need_kg"] == 1680
    assert plan["food"]["cost"] == 436800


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


def test_legacy_state_resets_when_plan_schema_changes(tmp_path: Path):
    path = tmp_path / "state.json"
    path.write_text('{"processed_hashes": ["old-hash"], "plan": {"food": {"need_kg": 8400}}}')
    state = StateStore(path).load()
    assert state["processed_hashes"] == []
    assert state["plan"] == {}


def test_bracket_headers_parse_metadata_and_hash_content_not_id():
    data_dir = Path(__file__).parent / "data"
    parsed = parse_messages_file(data_dir / "bracket_header_sample.txt")[0]
    assert parsed.msg_id == "case-1"
    assert parsed.sender == "sender@example.invalid"
    assert parsed.channel == "email"
    assert parsed.date.endswith("-11-14")
    assert parsed.text == "A sample message body."

    original = parse_message_text("id: same\ntext: original body")
    revised = parse_message_text("id: same\ntext: revised body")
    assert original.msg_id == revised.msg_id
    assert original.msg_hash != revised.msg_hash


def test_trace_ends_with_this_runs_token_total():
    from trace import TokenUsage, TraceLogger

    trace = TraceLogger()
    trace.add_decision(message_id="msg", rule="example", decision="kept", details="sample")
    trace.add_model_call(
        model_name="model", area_tag="reading", input_text="input", output_text="",
        usage=TokenUsage(), error="call failed; retrying: 429",
    )
    trace.add_model_call(
        model_name="model", area_tag="reading", input_text="input", output_text="{}",
        usage=TokenUsage(prompt_tokens=12, completion_tokens=3, total_tokens=15),
    )
    text = trace.to_text()
    assert "call failed; retrying: 429" in text
    assert "CALL #1" in text and "CALL #2" in text
    assert "tokens: prompt=not reported, completion=not reported, total=not reported" in text
    assert "tokens: prompt=12, completion=3, total=15" in text
    assert trace.to_text().rstrip().endswith(
        "TOTAL TOKENS (this run)\ntokens: prompt=12, completion=3, total=15"
    )


def test_groq_retry_is_traced_separately_with_reported_tokens():
    from groq_client import GroqClient

    class FakeCompletions:
        calls = 0

        def create(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("429 rate limit")
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content='{"ok":true}'))],
                usage=SimpleNamespace(prompt_tokens=9, completion_tokens=2, total_tokens=11),
            )

    completions = FakeCompletions()
    client = GroqClient.__new__(GroqClient)
    client.settings = SimpleNamespace(
        max_retries=1, retry_backoff_seconds=0, model_timeout_seconds=4, temperature=0,
    )
    client.client = SimpleNamespace(
        with_options=lambda **kwargs: SimpleNamespace(
            chat=SimpleNamespace(completions=completions)
        )
    )
    attempts = []
    payload, usage, output = client.call_json(
        model_name="candidate", system_prompt="system", user_prompt="user",
        on_attempt=lambda content, token_usage, error: attempts.append((content, token_usage, error)),
    )

    assert payload == {"ok": True}
    assert output == '{"ok":true}'
    assert len(attempts) == 2
    assert attempts[0][2].startswith("call failed; transport retrying: 429")
    assert attempts[0][1].total_tokens is None
    assert attempts[1][1].total_tokens == usage.total_tokens == 11


def test_json_mode_recovery_parses_object_without_response_format():
    from groq_client import GroqClient

    class FakeCompletions:
        request = None

        def create(self, **kwargs):
            self.request = kwargs
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content='prefix ```json\n{"ok":true}\n```'))],
                usage=SimpleNamespace(prompt_tokens=7, completion_tokens=4, total_tokens=11),
            )

    completions = FakeCompletions()
    client = GroqClient.__new__(GroqClient)
    client.settings = SimpleNamespace(
        max_retries=0, retry_backoff_seconds=0, model_timeout_seconds=4, temperature=0,
    )
    client.client = SimpleNamespace(
        with_options=lambda **kwargs: SimpleNamespace(
            chat=SimpleNamespace(completions=completions)
        )
    )
    payload, usage, _ = client.call_json(
        model_name="candidate", system_prompt="system", user_prompt="user", use_json_mode=False,
    )

    assert payload == {"ok": True}
    assert "response_format" not in completions.request
    assert usage.total_tokens == 11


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
