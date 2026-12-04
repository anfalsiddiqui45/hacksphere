"""Self-contained tabbed HTML report generation."""

from __future__ import annotations

import html
import json
from pathlib import Path


AREAS = ["shelter", "food", "transport", "medical", "budget", "shifts"]


def _pretty(obj: object) -> str:
    return html.escape(json.dumps(obj, indent=2, ensure_ascii=False))


def write_report(
    *, path: str, plan: dict, trace_dict: dict, rejected: list[dict], stale: list[dict],
    irrelevant: list[dict], decisions: list[dict], accepted: list[dict] | None = None,
    unreadable: list[dict] | None = None,
    changed_areas: list[str] | None = None,
) -> None:
    changed_areas = set(changed_areas or plan.get("meta", {}).get("areas_recomputed", []))
    unresolved = any((plan.get(a) or {}).get("unresolved") or (plan.get(a) or {}).get("infeasible") for a in AREAS)
    unresolved = unresolved or bool((plan.get("shelter") or {}).get("overflow_people", 0))
    unresolved = unresolved or any(
        float(pool.get("shortfall", 0) or 0) > 0
        for pool in (plan.get("budget") or {}).get("pools", {}).values()
    )
    overview = {
        "status": "UNRESOLVED" if unresolved else "PLAN READY",
        "areas_recomputed": sorted(changed_areas),
        "shelter_overflow_people": (plan.get("shelter") or {}).get("overflow_people"),
        "food_need_kg": (plan.get("food") or {}).get("need_kg"),
        "medical_cost": (plan.get("medical") or {}).get("cost"),
        "budget_pools": (plan.get("budget") or {}).get("pools", {}),
    }
    messages = {
        "accepted": accepted or [], "stale": stale, "irrelevant": irrelevant,
        "rejected": rejected, "unreadable": unreadable or [],
    }
    tabs: list[tuple[str, str, object]] = [("Overview", "overview", overview)]
    tabs.extend((area.title(), area, plan.get(area, {})) for area in AREAS)
    tabs.extend([("Trace", "trace", trace_dict), ("Messages", "messages", messages), ("Decisions", "decisions", decisions)])
    buttons = "".join(
        f'<button class="tab" role="tab" aria-selected="{str(i == 0).lower()}" data-target="tab-{key}">{html.escape(title)}</button>'
        for i, (title, key, _) in enumerate(tabs)
    )
    panels = "".join(
        f'<section class="panel" role="tabpanel" id="tab-{key}" {"" if i == 0 else "hidden"}><h2>{html.escape(title)}</h2><pre>{_pretty(data)}</pre></section>'
        for i, (title, key, data) in enumerate(tabs)
    )
    document = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Flood Relief Plan</title><style>
:root{{color-scheme:light;--ink:#18232d;--muted:#526272;--paper:#f4f7f8;--card:white;--accent:#087e70}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--paper);color:var(--ink);font:16px/1.5 system-ui,sans-serif}}
main{{max-width:1150px;margin:auto;padding:24px}}h1{{margin:0 0 4px}}.hint{{color:var(--muted);margin:0 0 20px}}
nav{{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:16px}}button{{border:1px solid #c9d6db;background:var(--card);color:var(--ink);padding:9px 13px;border-radius:8px;cursor:pointer}}
button[aria-selected=true]{{background:var(--accent);color:white;border-color:var(--accent)}}.panel{{background:var(--card);border:1px solid #dce5e8;border-radius:12px;padding:18px}}
.panel[hidden]{{display:none}}pre{{white-space:pre-wrap;overflow-wrap:anywhere;background:#f7f9fa;padding:14px;border-radius:8px;max-height:70vh;overflow:auto}}
</style></head><body><main><h1>Flood Relief Camp and Supply Distribution</h1>
<p class="hint">Current plan, message decisions, and model-call audit. Areas recomputed: {html.escape(", ".join(sorted(changed_areas)) or "none this run")}.</p>
<nav role="tablist" aria-label="Report sections">{buttons}</nav>{panels}</main>
<script>document.querySelectorAll('.tab').forEach(b=>b.addEventListener('click',()=>{{
document.querySelectorAll('.tab').forEach(x=>x.setAttribute('aria-selected','false'));
document.querySelectorAll('.panel').forEach(x=>x.hidden=true);b.setAttribute('aria-selected','true');
document.getElementById(b.dataset.target).hidden=false;
}}));</script></body></html>"""
    Path(path).write_text(document, encoding="utf-8")
