"""Self-contained HTML report generation."""

from __future__ import annotations

import html
import json
from pathlib import Path


def _pretty(obj: object) -> str:
		return html.escape(json.dumps(obj, indent=2, ensure_ascii=False))


def write_report(
		*,
		path: str,
		plan: dict,
		trace_dict: dict,
		rejected: list[dict],
		stale: list[dict],
		irrelevant: list[dict],
		decisions: list[dict],
) -> None:
		sections = []
		for area in ["shelter", "food", "transport", "medical", "budget", "shifts"]:
				sections.append(
						f"<section><h2>{area.title()}</h2><pre>{_pretty(plan.get(area, {}))}</pre></section>"
				)

		html_text = f"""<!doctype html>
<html lang=\"en\">
<head>
	<meta charset=\"utf-8\" />
	<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\" />
	<title>Flood Relief Plan Report</title>
	<style>
		:root {{ --bg:#f4efe6; --card:#fffaf2; --ink:#1f2937; --muted:#6b7280; --accent:#9a3412; }}
		body {{ margin:0; font-family: 'Source Sans 3', 'Segoe UI', sans-serif; color:var(--ink); background:linear-gradient(180deg,#f9f6f0 0%, #efe8dc 100%); }}
		.wrap {{ max-width:1100px; margin:0 auto; padding:24px; }}
		h1,h2 {{ font-family:'Merriweather', serif; color:#7c2d12; }}
		section,.panel {{ background:var(--card); border:1px solid #e8ddcb; border-radius:14px; padding:16px; margin-bottom:16px; box-shadow:0 6px 18px rgba(0,0,0,.05); }}
		pre {{ white-space: pre-wrap; word-break: break-word; background:#fff; border:1px solid #eee1ce; border-radius:10px; padding:12px; }}
		.grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(280px,1fr)); gap:14px; }}
	</style>
</head>
<body>
	<div class=\"wrap\">
		<h1>Flood Relief Camp and Supply Distribution</h1>
		<div class=\"grid\">
			{''.join(sections)}
		</div>
		<div class=\"panel\"><h2>Trace Panel</h2><pre>{_pretty(trace_dict)}</pre></div>
		<div class=\"panel\"><h2>Rejected / Stale / Irrelevant Messages</h2><pre>{_pretty({'rejected': rejected, 'stale': stale, 'irrelevant': irrelevant})}</pre></div>
		<div class=\"panel\"><h2>Decision Log</h2><pre>{_pretty(decisions)}</pre></div>
	</div>
</body>
</html>
"""
		Path(path).write_text(html_text, encoding="utf-8")
