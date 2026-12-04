"""Tolerant parser for messy multi-channel flood-relief messages."""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional


KEY_PATTERNS = {
	"sender": re.compile(r"^(sender|from|author)\s*[:=-]\s*(.+)$", re.IGNORECASE),
	"channel": re.compile(r"^(channel|source|medium)\s*[:=-]\s*(.+)$", re.IGNORECASE),
	"date": re.compile(r"^(date|time|timestamp)\s*[:=-]\s*(.+)$", re.IGNORECASE),
	"id": re.compile(r"^(id|msg|message)\s*[:=-]\s*(.+)$", re.IGNORECASE),
	"text": re.compile(r"^(text|body|message_text|content)\s*[:=-]\s*(.*)$", re.IGNORECASE),
}

DATE_FORMATS = [
	"%Y-%m-%d",
	"%Y/%m/%d",
	"%d-%m-%Y",
	"%d/%m/%Y",
	"%Y-%m-%d %H:%M",
	"%Y/%m/%d %H:%M",
	"%d-%m-%Y %H:%M",
	"%d/%m/%Y %H:%M",
]
SHORT_DATE_FORMATS = ["%d %b", "%d %B", "%b %d", "%B %d"]
COMBINED_HEADER = re.compile(
	r"^\[(?P<id>[^\]]+)\]\s*From:\s*(?P<sender>.*?)\s*\|\s*"
	r"Channel:\s*(?P<channel>.*?)\s*\|\s*Date:\s*(?P<date>.+?)\s*$",
	re.IGNORECASE,
)


@dataclass
class ParsedMessage:
	msg_id: str
	sender: str
	channel: str
	date: str
	text: str
	raw: str
	msg_hash: str

	def to_dict(self) -> dict:
		return asdict(self)


def _normalize_whitespace(value: str) -> str:
	return re.sub(r"\s+", " ", value.strip())


def _compute_hash(content: str) -> str:
	# Normalize only platform line endings. Whitespace and exact source wording are content.
	normalized = content.replace("\r\n", "\n").replace("\r", "\n")
	return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _parse_date(raw_date: str) -> str:
	value = raw_date.strip()
	for fmt in DATE_FORMATS:
		try:
			return datetime.strptime(value, fmt).strftime("%Y-%m-%d")
		except ValueError:
			continue
	for fmt in SHORT_DATE_FORMATS:
		try:
			parsed = datetime.strptime(value, fmt)
			return parsed.replace(year=datetime.now().year).strftime("%Y-%m-%d")
		except ValueError:
			continue
	# Keep original string if unknown; resolver can still compare lexically when needed.
	return value


def _extract_message(block: str, index: int) -> ParsedMessage:
	sender = "unknown"
	channel = "unknown"
	date = "unknown"
	msg_id = f"msg-{index}"
	body_lines: list[str] = []
	text_mode = False

	for line in block.splitlines():
		stripped = line.strip()
		if not stripped:
			if text_mode:
				body_lines.append("")
			continue

		if text_mode:
			body_lines.append(line)
			continue

		header = COMBINED_HEADER.match(stripped)
		if header:
			msg_id = _normalize_whitespace(header.group("id")) or msg_id
			sender = header.group("sender").strip() or sender
			channel = header.group("channel").strip() or channel
			date = _parse_date(header.group("date"))
			continue

		matched = False
		for key, pattern in KEY_PATTERNS.items():
			m = pattern.match(stripped)
			if not m:
				continue
			matched = True
			value = m.group(2).strip()
			if key == "sender":
				sender = value or sender
			elif key == "channel":
				channel = value or channel
			elif key == "date":
				date = _parse_date(value) if value else date
			elif key == "id":
				msg_id = _normalize_whitespace(value) or msg_id
			elif key == "text":
				text_mode = True
				if value:
					body_lines.append(value)
			break

		if not matched:
			body_lines.append(line)

	text = "\n".join(body_lines).strip() or block.strip()
	msg_hash = _compute_hash(block)
	return ParsedMessage(
		msg_id=msg_id,
		sender=sender,
		channel=channel,
		date=date,
		text=text,
		raw=block,
		msg_hash=msg_hash,
	)


def split_message_blocks(content: str) -> list[str]:
	content = content.replace("\r\n", "\n").replace("\r", "\n")

	def split_by_headers(text: str) -> list[str]:
		header_re = re.compile(
			r"(?im)^\s*(?:(?:id|msg|message)\s*[:=-]\s*.+|"
			r"\[\s*[^\]]+\s*\]\s*From\s*:\s*.+)$"
		)
		starts = [m.start() for m in header_re.finditer(text)]
		if not starts:
			return [text.strip()] if text.strip() else []
		blocks_local: list[str] = []
		for idx, start in enumerate(starts):
			end = starts[idx + 1] if idx + 1 < len(starts) else len(text)
			block = text[start:end].strip()
			if block:
				blocks_local.append(block)
		return blocks_local

	# Prefer explicit separators when present.
	if "\n---\n" in content:
		blocks: list[str] = []
		for chunk in [b.strip() for b in content.split("\n---\n") if b.strip()]:
			blocks.extend(split_by_headers(chunk))
		if blocks:
			return blocks

	# Detect repeated message headers in concatenated files.
	blocks = split_by_headers(content)
	if blocks and len(blocks) > 1:
		return blocks

	# Fallback: blank-line based segmentation.
	blocks = [b.strip() for b in re.split(r"\n\s*\n", content) if b.strip()]
	return blocks if blocks else [content.strip()]


def parse_messages_file(path: str | Path) -> list[ParsedMessage]:
	raw = Path(path).read_text(encoding="utf-8")
	blocks = split_message_blocks(raw)
	messages = [_extract_message(block, idx + 1) for idx, block in enumerate(blocks)]
	return messages


def parse_message_text(text: str, fallback_index: int = 1) -> ParsedMessage:
	return _extract_message(text, fallback_index)
