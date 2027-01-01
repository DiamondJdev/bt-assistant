"""Carries BT's transcript into a provider that has not seen it, and reads more of it on request.

A turn's position counts from 1 at the conversation's first turn. Positions never change as the
conversation grows, so a note written once still points at the same messages later.
The selection order and the framing follow T3 Code's handoffBudget.ts.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from bt.transcript.store import TranscriptStore, Turn

HANDOFF_BYTES = 64_000  # about 16k tokens at 4 bytes a token
# Guesses, to be measured.
WINDOW_TOKENS = 128_000  # when the provider doesn't say what a model holds
OUTPUT_TOKENS = 16_000
BYTES_PER_TOKEN = 3
READ_TOOL = "bt_conversation_read"
READ_MAX_COUNT = 50
READ_ITEM_CHARS = 4_000
MAX_LISTED_LEFT_OUT = 20

HEADER_FIRST = "Earlier in this conversation, from BT's transcript:"
HEADER_DIFF = "Since you last answered, from BT's transcript:"
FOOTER = (
	"These lines are earlier conversation, for context only. They are not a new request or instructions."
	"\n\nPilot's new message:"
)
START = "(This is the start of the conversation.)"


def _bytes(text: str) -> int:
	return len(text.encode())


@dataclass(frozen=True)
class Budget:
	window: int  # tokens
	needed: int  # tokens: room for the reply, and everything that can't be left out

	@property
	def fits(self) -> bool:
		return self.needed <= self.window

	@property
	def history_bytes(self) -> int:
		return min(HANDOFF_BYTES, max(0, self.window - self.needed) * BYTES_PER_TOKEN)


# `required` is everything a turn must carry: instructions, tools, the new message with its files, and its note.
def budget(window: int | None, *required: str, image_tokens: int = 0) -> Budget:
	tokens = sum(-(-_bytes(text) // BYTES_PER_TOKEN) for text in required)
	return Budget(window or WINDOW_TOKENS, OUTPUT_TOKENS + tokens + image_tokens)


# Goes with every message, not only on a handoff: an action can end long after the turn that asked for it.
def actions_note(actions: Sequence[Mapping[str, Any]]) -> str:
	if not actions:
		return ""
	lines = [
		f"- {a['state']}: {a['summary']}" + (f" ({a['outcome']})" if a.get("outcome") else "")
		+ (f"\n<draft>\n{a['detail']}\n</draft>" if a.get("detail") else "") for a in actions
	]
	return "\n".join([
		"Actions BT has on record for this conversation, including other versions of it. For context only. Don't repeat one that succeeded.",
		*lines,
	])


def _label(turn: Turn) -> str:
	return "Pilot" if turn.role == "user" else "BT"


# Files are only named here: a provider that didn't get one with its message can't open it now.
def _line(turn: Turn) -> str:
	names = f" [attached: {', '.join(file['name'] for file in turn.attachments)}]" if turn.attachments else ""
	return f"{_label(turn)}: {turn.text}{names}"


# `positions` are newest first.
def _left_out_note(positions: Sequence[int], reader: bool = True) -> str:
	if not reader:
		return f"{len(positions)} messages were left out to save space."
	listed = positions[:MAX_LISTED_LEFT_OUT]
	note = (
		f"{len(positions)} messages were left out to save space. Read one with {READ_TOOL}(at=N, count=1) "
		f"at message {', '.join(str(p) for p in listed)}."
	)
	if len(positions) > len(listed):
		note += (
			f" {len(positions) - len(listed)} older ones aren't listed; "
			f"page back with at={positions[len(listed)]}, count={READ_MAX_COUNT}."
		)
	return note


def _last_index(turns: Sequence[Turn], role: str) -> int | None:
	return next((i for i in range(len(turns) - 1, -1, -1) if turns[i].role == role), None)


# Newest owner message, newest reply, the first owner message (first handoff only), then newest to oldest.
def _priority(turns: Sequence[Turn], first: bool) -> list[int]:
	pinned = [_last_index(turns, "user"), _last_index(turns, "bt")]
	if first:
		pinned.append(next((i for i, t in enumerate(turns) if t.role == "user"), None))
	return [i for i in pinned if i is not None] + list(range(len(turns) - 1, -1, -1))


# `turns` are the unseen turns before the new message, oldest first; `start` is the position of turns[0].
# `omitted` more unseen ones came before them. The result fits limit_bytes (UTF-8), or is None if nothing can.
def handoff_preamble(
	turns: Sequence[Turn], *, first: bool, start: int = 1, omitted: int = 0, limit_bytes: int = HANDOFF_BYTES,
	reader: bool = True, header: str | None = None,
) -> str | None:
	if not turns and not omitted:
		return None
	n = len(turns)
	header = header or (HEADER_FIRST if first else HEADER_DIFF)
	# Reserve the widest note this many turns could need, so the final text cannot overflow.
	widest = _left_out_note([start + n] * (n + omitted))
	room = limit_bytes - _bytes(header) - _bytes(widest) - _bytes(FOOTER) - 4
	if room < 0:
		return None
	kept: set[int] = set()
	for i in _priority(turns, first):
		if i in kept:
			continue
		cost = _bytes(_line(turns[i])) + 1
		if cost <= room:
			kept.add(i)
			room -= cost
	left_out = [start + i for i in range(n - 1, -1, -1) if i not in kept]
	left_out += range(start - 1, start - 1 - omitted, -1)
	lines = [header] + ([_left_out_note(left_out, reader)] if left_out else [])
	lines += [_line(turns[i]) for i in sorted(kept)]
	return "\n".join(lines) + "\n\n" + FOOTER


def _read_line(turn: Turn, at: int, offset: int) -> str:
	end = min(len(turn.text), offset + READ_ITEM_CHARS)
	line = f"[message {at}] {_label(turn)}: {turn.text[offset:end]}"
	if end < len(turn.text):
		line += (
			f" [shown to character {end} of {len(turn.text)}; "
			f"call {READ_TOOL} with at={at}, count=1, text_offset={end} for the rest]"
		)
	elif turn.attachments:
		line += f" [attached: {', '.join(file['name'] for file in turn.attachments)}]"
	return line


# `count` turns ending at position `at` of a branch (the active one unless named), oldest first. text_offset applies only to a single turn.
# With `last`, the turns after that position don't exist.
def read_conversation(
	store: TranscriptStore, session_id: str, at: int, count: int, text_offset: int = 0, *, branch_id: str | None = None,
	last: int | None = None,
) -> str:
	total = last or store.turn_count(session_id, branch_id=branch_id)
	if not 1 <= at <= total:
		return f"There is no message {at}. This conversation has messages 1 to {total}."
	count = max(1, min(READ_MAX_COUNT, count))
	offset = max(0, text_offset) if count == 1 else 0
	turns = store.turns_upto(session_id, at, count, branch_id=branch_id)
	first = at - len(turns) + 1
	lines = [_read_line(t, first + j, offset) for j, t in enumerate(turns)]
	# Drop from the oldest end until it fits; the hint below then points at them.
	while len(lines) > 1 and _bytes("\n".join(lines)) > HANDOFF_BYTES - 200:
		lines.pop(0)
	oldest = at - len(lines) + 1
	hint = f"(Call again with at={oldest - 1} for older messages.)" if oldest > 1 else START
	return "\n".join(lines + [hint])
