"""Carries BT's transcript into a provider session that starts without it."""

from __future__ import annotations

from collections.abc import Sequence

from bt.transcript.store import Turn

HEADER = "Earlier in this conversation, from BT's transcript:\n"
DROPPED = "Older messages were left out.\n"


# The newest turns that fit in limit_bytes (UTF-8), oldest first. A turn too big to fit is skipped.
def history_preamble(turns: Sequence[Turn], limit_bytes: int = 64_000) -> str | None:
	if not turns:
		return None
	budget = limit_bytes - len(HEADER.encode()) - len(DROPPED.encode())
	kept: list[str] = []
	for turn in reversed(turns):
		line = f"{'Pilot' if turn.role == 'user' else 'BT'}: {turn.text}"
		cost = len(line.encode()) + 1
		if cost <= budget:
			budget -= cost
			kept.append(line)
	body = HEADER + "\n".join(reversed(kept))
	return body if len(kept) == len(turns) else DROPPED + body
