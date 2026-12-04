"""Entry point for the Flood Relief Camp and Supply Distribution planner."""

from __future__ import annotations

import json
import sys
import time
import webbrowser
from pathlib import Path

from config import get_settings
from parse import parse_messages_file
from planner import PLAN_HORIZON_DAYS, build_plan, operation_horizon_conflicts
from reader import extract_messages_with_fallback
from report import write_report
from resolver import resolve_records
from router import expected_model_areas_for_run, impacted_areas
from state import StateStore, mark_messages_processed, select_unprocessed_messages
from trace import TraceLogger, trace_history_to_text
from ui import render_terminal_output
from validator import evaluate_new_message


def _usage() -> str:
    return "Usage: python run.py messages.txt"


def _set_message_status(
    statuses: dict[str, dict], *, message_hash: str | None, message_id: str | None,
    status: str, reason: str,
) -> None:
    key = message_hash or f"unhashed:{message_id}"
    statuses[key] = {
        "id": message_id,
        "message_hash": message_hash,
        "status": status,
        "reason": reason,
    }


def _record_fact_conflicts(
    tracer: TraceLogger, decision_log: list[dict], stale_rows: list[dict]
) -> None:
    """Trace fact-level supersession separately from each message's final status."""
    for row in stale_rows:
        decision = {
            "message_id": row.get("id"),
            "rule": "fact_conflict_resolution",
            "decision": "superseded",
            "details": row.get("reason", "fact was superseded during conflict resolution"),
        }
        decision_log.append(decision)
        tracer.add_decision(
            message_id=decision["message_id"],
            rule=decision["rule"],
            decision=decision["decision"],
            details=decision["details"],
        )


def _record_horizon_conflicts(
    tracer: TraceLogger, decision_log: list[dict], facts: list[dict]
) -> set[str]:
    conflict_ids: set[str] = set()
    for fact in operation_horizon_conflicts(facts):
        message_id = str(fact.get("source_message_id", ""))
        conflict_ids.add(message_id)
        reason = (
            f"ignored stated operation duration {fact.get('value')} {fact.get('unit')}; "
            f"task requires a {PLAN_HORIZON_DAYS}-day horizon"
        )
        decision = {
            "message_id": message_id or None,
            "rule": "fixed_operation_horizon",
            "decision": "kept_required_horizon",
            "details": reason,
        }
        decision_log.append(decision)
        tracer.add_decision(
            message_id=decision["message_id"],
            rule=decision["rule"],
            decision=decision["decision"],
            details=decision["details"],
        )
    return conflict_ids


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(_usage())
        return 2

    input_path = Path(argv[1])
    if not input_path.exists() or not input_path.is_file():
        print(f"Input file not found: {input_path}")
        return 2

    settings = get_settings()
    tracer = TraceLogger()
    state_store = StateStore(Path(settings.state_file))
    state = state_store.load()

    all_messages = parse_messages_file(input_path)
    processed_hashes = set(state.get("processed_hashes", []))
    new_messages = select_unprocessed_messages(all_messages, processed_hashes)
    first_run = not processed_hashes
    run_budget = settings.first_run_timeout_seconds if first_run else settings.update_timeout_seconds
    deadline_monotonic = time.monotonic() + run_budget

    model_areas = expected_model_areas_for_run(len(new_messages))
    print(f"Expected model areas before run: {model_areas}")

    tracer.add_decision(
        message_id=None,
        rule="run_initialization",
        decision="initialized",
        details=(
            f"Loaded settings. primary={settings.primary_model}, fallback={settings.fallback_model}, "
            f"new_messages={len(new_messages)}. Priority: life-saving cold-chain/medical, food, shelter/bedding, comfort; "
            "restricted fund pools never cross."
        ),
    )

    if not new_messages:
        plan = state.get("plan", {})
        trace_dict = tracer.to_dict()
        full_trace_text = trace_history_to_text([*state.get("trace_history", []), tracer.to_dict()])
        Path(settings.trace_file).write_text(full_trace_text, encoding="utf-8")
        Path(settings.plan_file).write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")
        write_report(
            path=settings.report_file,
            plan=plan,
            trace_dict={"runs": state.get("trace_history", []), "current_run": trace_dict},
            rejected=state.get("rejected_messages", []),
            stale=state.get("stale_messages", []),
            irrelevant=state.get("irrelevant_messages", []),
            decisions=state.get("decision_log", []),
            accepted=state.get("accepted_messages", []),
            unreadable=state.get("unreadable_messages", []),
            changed_areas=[],
        )
        render_terminal_output(
            plan=plan,
            trace_dict=trace_dict,
            rejected=state.get("rejected_messages", []),
            stale=state.get("stale_messages", []),
            irrelevant=state.get("irrelevant_messages", []),
            expected_model_areas=model_areas,
        )
        print(tracer.to_text())
        _open_report(settings.report_file)
        return 0

    previous_plan = dict(state.get("plan", {}))
    facts = list(state.get("facts", []))
    rejected = list(state.get("rejected_messages", []))
    stale = list(state.get("stale_messages", []))
    irrelevant = list(state.get("irrelevant_messages", []))
    accepted = list(state.get("accepted_messages", []))
    message_statuses = dict(state.get("message_statuses", {}))
    unreadable = list(state.get("unreadable_messages", []))
    decision_log = list(state.get("decision_log", []))

    extracted_rows: list[dict] = []
    unreadable_rows: list[dict] = []
    areas: list[str] = []

    if first_run:
        extracted_rows, unreadable_rows = extract_messages_with_fallback(
            messages=new_messages,
            settings=settings,
            tracer=tracer,
            deadline_monotonic=deadline_monotonic,
        )
    else:
        # Updates: one model call per new message, enabling per-message rejection.
        for msg in new_messages:
            rows, unreadable = extract_messages_with_fallback(
                messages=[msg],
                settings=settings,
                tracer=tracer,
                deadline_monotonic=deadline_monotonic,
            )
            extracted_rows.extend(rows)
            unreadable_rows.extend(unreadable)

    if first_run:
        resolved = resolve_records(extracted_rows, facts)
        candidate_facts = resolved["facts"]
        areas = impacted_areas(resolved["changed_keys"], full_recompute=True)
        candidate_plan = build_plan(candidate_facts, areas, previous_plan)
        # First run applies dataset globally; unresolved conflicts are shown, not hidden.
        final_plan = candidate_plan
        facts = candidate_facts
        stale.extend(resolved["stale"])
        irrelevant.extend(resolved["irrelevant"])
        decision_log.extend(d for d in resolved["decisions"] if d.get("rule") != "irrelevant_filter")
        _record_fact_conflicts(tracer, decision_log, resolved["stale"])
        horizon_conflict_ids = _record_horizon_conflicts(tracer, decision_log, facts)
        active_source_ids = {str(f.get("source_message_id")) for f in facts if f.get("source_message_id") is not None}
        for d in resolved["decisions"]:
            if d.get("rule") == "irrelevant_filter":
                continue
            tracer.add_decision(
                message_id=d.get("message_id"),
                rule=d.get("rule", "resolver"),
                decision=d.get("decision", "applied"),
                details=d.get("details", ""),
            )
        stale_by_id: dict[str, list[dict]] = {}
        for stale_row in resolved["stale"]:
            stale_by_id.setdefault(str(stale_row.get("id")), []).append(stale_row)
            if stale_row.get("message_hash") and str(stale_row.get("id")) not in active_source_ids:
                _set_message_status(
                    message_statuses, message_hash=stale_row.get("message_hash"),
                    message_id=stale_row.get("id"), status="stale", reason=stale_row.get("reason", ""),
                )
        irrelevant_by_id = {str(row.get("id")): row for row in resolved["irrelevant"]}
        for row in extracted_rows:
            message_id = str(row.get("id"))
            if message_id in irrelevant_by_id:
                status, reason = "irrelevant", str(irrelevant_by_id[message_id].get("reason", "marked irrelevant by reader"))
            elif message_id in stale_by_id and message_id not in active_source_ids:
                status = "stale"
                reason = "; ".join(str(item.get("reason", "superseded")) for item in stale_by_id[message_id])
            else:
                status = "accepted"
                reason = "extracted facts applied to the initial plan" if row.get("items") else "message read; no actionable fact extracted"
                if str(row.get("id")) in horizon_conflict_ids:
                    reason += f"; conflicting duration ignored under the required {PLAN_HORIZON_DAYS}-day horizon"
            _set_message_status(message_statuses, message_hash=row.get("msg_hash"), message_id=row.get("id"), status=status, reason=reason)
            decision_log.append({"message_id": row.get("id"), "rule": "initial_message_status", "decision": status, "details": reason})
            tracer.add_decision(message_id=row.get("id"), rule="initial_message_status", decision=status, details=reason)
    else:
        final_plan = previous_plan
        for row in extracted_rows:
            if row.get("kind") == "irrelevant":
                resolved = resolve_records([row], facts)
                irrelevant.extend(resolved["irrelevant"])
                reason = resolved["irrelevant"][0].get("reason", "irrelevant message") if resolved["irrelevant"] else "irrelevant message"
                _set_message_status(message_statuses, message_hash=row.get("msg_hash"), message_id=row.get("id"), status="irrelevant", reason=reason)
                decision_log.append({"message_id": row.get("id"), "rule": "irrelevant_filter", "decision": "irrelevant", "details": reason})
                tracer.add_decision(message_id=row.get("id"), rule="irrelevant_filter", decision="irrelevant", details=reason)
                continue
            resolved = resolve_records([row], facts)
            candidate_facts = resolved["facts"]
            areas = impacted_areas(resolved["changed_keys"], full_recompute=False) if resolved["changed_keys"] else []
            candidate_plan = build_plan(candidate_facts, areas, final_plan)
            verdict = evaluate_new_message(
                new_message=row,
                candidate_plan=candidate_plan,
                previous_plan=final_plan,
                facts=candidate_facts,
            )
            if verdict["accepted"]:
                final_plan = verdict["final_plan"]
                facts = candidate_facts
                stale.extend(resolved["stale"])
                irrelevant.extend(resolved["irrelevant"])
                decision_log.extend(resolved["decisions"])
                for d in resolved["decisions"]:
                    tracer.add_decision(
                        message_id=d.get("message_id"),
                        rule=d.get("rule", "resolver"),
                        decision=d.get("decision", "applied"),
                        details=d.get("details", ""),
                    )
                _record_fact_conflicts(tracer, decision_log, resolved["stale"])
                active_source_ids = {str(f.get("source_message_id")) for f in facts if f.get("source_message_id") is not None}
                for stale_row in resolved["stale"]:
                    if stale_row.get("message_hash") and str(stale_row.get("id")) not in active_source_ids:
                        _set_message_status(message_statuses, message_hash=stale_row.get("message_hash"), message_id=stale_row.get("id"), status="stale", reason=stale_row.get("reason", ""))
                current_stale = [item for item in resolved["stale"] if str(item.get("id")) == str(row.get("id"))]
                current_active = any(str(f.get("source_message_id")) == str(row.get("id")) for f in facts)
                if current_stale and not current_active:
                    status, reason = "stale", "; ".join(str(item.get("reason", "superseded")) for item in current_stale)
                else:
                    status, reason = "accepted", "message applied to the plan"
                _set_message_status(message_statuses, message_hash=row.get("msg_hash"), message_id=row.get("id"), status=status, reason=reason)
                decision_log.append({"message_id": row.get("id"), "rule": "update_validation", "decision": status, "details": reason})
                tracer.add_decision(
                    message_id=row.get("id"),
                    rule="update_validation",
                    decision=status,
                    details=reason,
                )
            else:
                rejected.append({"id": row.get("id"), "reason": verdict["reason"]})
                _set_message_status(message_statuses, message_hash=row.get("msg_hash"), message_id=row.get("id"), status="rejected", reason=verdict["reason"])
                decision_log.append({"message_id": row.get("id"), "rule": "update_validation", "decision": "rejected", "details": verdict["reason"]})
                tracer.add_decision(
                    message_id=row.get("id"),
                    rule="update_validation",
                    decision="rejected",
                    details=verdict["reason"],
                )

    unreadable_ids = {row.get("id") for row in unreadable_rows}
    message_hash_by_id = {m.msg_id: m.msg_hash for m in new_messages}
    for row in unreadable_rows:
        reason = str(row.get("reason", "model could not read this message"))
        entry = {"id": row.get("id"), "reason": reason}
        unreadable.append(entry)
        _set_message_status(message_statuses, message_hash=message_hash_by_id.get(row.get("id")), message_id=row.get("id"), status="unreadable", reason=reason)
        decision_log.append({"message_id": row.get("id"), "rule": "reader_failure", "decision": "unreadable", "details": reason})
        tracer.add_decision(message_id=row.get("id"), rule="reader_failure", decision="unreadable", details=reason)
    mark_messages_processed(state, [m for m in new_messages if m.msg_id not in unreadable_ids])
    statuses = list(message_statuses.values())
    accepted = [row for row in statuses if row.get("status") == "accepted"]
    stale = [row for row in statuses if row.get("status") == "stale"]
    irrelevant = [row for row in statuses if row.get("status") == "irrelevant"]
    rejected = [row for row in statuses if row.get("status") == "rejected"]
    unreadable = [row for row in statuses if row.get("status") == "unreadable"]
    state["facts"] = facts
    state["plan"] = final_plan
    state["rejected_messages"] = rejected
    state["stale_messages"] = stale
    state["irrelevant_messages"] = irrelevant
    state["accepted_messages"] = accepted
    state["message_statuses"] = message_statuses
    state["unreadable_messages"] = unreadable
    state["decision_log"] = decision_log
    state.setdefault("trace_history", []).append(tracer.to_dict())
    state_store.save(state)

    trace_text = tracer.to_text()
    full_trace_text = trace_history_to_text(state.get("trace_history", []))
    trace_dict = tracer.to_dict()
    Path(settings.trace_file).write_text(full_trace_text, encoding="utf-8")
    Path(settings.plan_file).write_text(json.dumps(final_plan, indent=2, ensure_ascii=False), encoding="utf-8")

    write_report(
        path=settings.report_file,
        plan=final_plan,
        trace_dict={"runs": state.get("trace_history", []), "current_run": trace_dict},
        rejected=rejected,
        stale=stale,
        irrelevant=irrelevant,
        decisions=decision_log,
        accepted=accepted,
        unreadable=unreadable,
        changed_areas=areas if new_messages else [],
    )

    render_terminal_output(
        plan=final_plan,
        trace_dict=trace_dict,
        rejected=rejected,
        stale=stale,
        irrelevant=irrelevant,
        expected_model_areas=model_areas,
    )
    print(trace_text)
    _open_report(settings.report_file)
    return 0


def _open_report(path: str) -> None:
    try:
        webbrowser.open(Path(path).resolve().as_uri())
    except Exception as exc:  # browser launch is optional in headless judging environments
        print(f"Could not open report automatically: {exc}")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
