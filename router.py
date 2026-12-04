"""Route changed fact keys to affected planning areas for incremental recompute."""

from __future__ import annotations


ALL_AREAS = ["shelter", "food", "transport", "medical", "budget", "shifts"]

DEPENDENCIES = {
	"shelter": {"food", "budget", "shifts"},
	"food": {"budget", "transport"},
	"transport": {"budget"},
	"medical": {"budget", "transport", "shifts"},
	"budget": set(),
	"shifts": set(),
}


def _area_from_key(key: str) -> str:
	area = key.split("|", 1)[0].strip().lower()
	return area if area in ALL_AREAS else "other"


def impacted_areas(changed_keys: list[str], full_recompute: bool) -> list[str]:
	if full_recompute:
		return list(ALL_AREAS)

	impacted: set[str] = set()
	for key in changed_keys:
		area = _area_from_key(key)
		if area in ALL_AREAS:
			impacted.add(area)

	# Expand with dependencies transitively.
	queue = list(impacted)
	while queue:
		cur = queue.pop(0)
		for dep in DEPENDENCIES.get(cur, set()):
			if dep not in impacted:
				impacted.add(dep)
				queue.append(dep)

	if not impacted:
		# If unknown keys changed, recompute safely.
		return list(ALL_AREAS)
	return [area for area in ALL_AREAS if area in impacted]


def expected_model_areas_for_run(new_message_count: int) -> list[str]:
	return ["reading"] if new_message_count > 0 else []
