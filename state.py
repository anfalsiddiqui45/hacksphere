"""State persistence and incremental tracking with content hashes."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from parse import ParsedMessage


@dataclass
class StateStore:
	path: Path

	def load(self) -> dict[str, Any]:
		if not self.path.exists():
			return {
				"processed_hashes": [],
				"facts": [],
				"messages": {},
				"plan": {},
				"trace_history": [],
				"rejected_messages": [],
				"stale_messages": [],
				"irrelevant_messages": [],
				"decision_log": [],
				"message_statuses": {},
				"unreadable_messages": [],
			}
		try:
			return json.loads(self.path.read_text(encoding="utf-8"))
		except json.JSONDecodeError:
			# Corrupt state should not crash the run; reset to safe empty state.
			return {
				"processed_hashes": [],
				"facts": [],
				"messages": {},
				"plan": {},
				"trace_history": [],
				"rejected_messages": [],
				"stale_messages": [],
				"irrelevant_messages": [],
				"decision_log": [],
				"message_statuses": {},
				"unreadable_messages": [],
			}

	def save(self, data: dict[str, Any]) -> None:
		self.path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def select_unprocessed_messages(
	messages: list[ParsedMessage],
	processed_hashes: set[str],
) -> list[ParsedMessage]:
	return [m for m in messages if m.msg_hash not in processed_hashes]


def mark_messages_processed(state: dict[str, Any], messages: list[ParsedMessage]) -> None:
	processed_hashes = set(state.get("processed_hashes", []))
	msg_map = state.setdefault("messages", {})
	for message in messages:
		processed_hashes.add(message.msg_hash)
		msg_map[message.msg_hash] = message.to_dict()
	state["processed_hashes"] = sorted(processed_hashes)
