"""Chat's list of conversations, and searching it by title and by what was said."""

from __future__ import annotations

import sqlite3
from typing import Any

from bt.transcript import pitches
from bt.transcript.branches import PATH
from bt.transcript.inbox import INBOX

BEFORE, AFTER = 40, 120  # how much of a message is shown around a match

_COLUMNS = ("id", "label", "updated_at", "provider", "fallback_from")
_LIST = f"""
	SELECT s.id, COALESCE(s.label,
		(SELECT substr(text, 1, 80) FROM turns WHERE session_id = s.id ORDER BY ts, rowid LIMIT 1),
		'New conversation') AS shown,
	MAX(COALESCE((SELECT MAX(ts) FROM turns WHERE session_id = s.id), 0), s.started_at) AS updated,
	s.provider, s.fallback_from, s.active_branch
	FROM sessions s WHERE s.id != '{INBOX}' AND {pitches.IN_CHAT}"""
_NEWEST = " ORDER BY updated DESC"


def listed(conn: sqlite3.Connection, limit: int) -> list[dict[str, Any]]:
	"""The newest conversations. Call under the store's lock, as with everything here."""
	return [dict(zip(_COLUMNS, row)) for row in conn.execute(f"{_LIST}{_NEWEST} LIMIT ?", (limit,))]


def matching(conn: sqlite3.Connection, query: str, limit: int) -> list[dict[str, Any]]:
	"""The newest conversations with `query` in their title or on their active branch, and its last message with it."""
	# ponytail: reads every message (78 ms for 52 MB on a Mac). Add an FTS5 index if that gets slow.
	words = query.casefold()
	# LIKE ignores case only from A to Z.
	conn.create_function("mentions", 1, lambda text: words in text.casefold())
	rows = conn.execute(
		f"{_LIST} AND (mentions(shown) OR EXISTS (SELECT 1 FROM turns WHERE session_id = s.id AND mentions(text))){_NEWEST}"
	).fetchall()
	found: list[dict[str, Any]] = []
	for row in rows:
		match = _last_match(conn, row[0], row[5], words)
		if match or words in row[1].casefold():  # or it's only on another branch
			found.append({**dict(zip(_COLUMNS, row)), "match": match})
			if len(found) == limit:
				break
	return found


def _last_match(conn: sqlite3.Connection, session_id: str, branch_id: str, words: str) -> dict[str, Any] | None:
	row = conn.execute(
		f"{PATH} SELECT id, text, (SELECT COUNT(*) FROM path) - at + 1 FROM path WHERE mentions(text) ORDER BY at DESC LIMIT 1",
		{"session": session_id, "branch": branch_id},
	).fetchone()
	# from_end counts back from the newest message, which is 1.
	return {"turn_id": row[0], "text": _around(row[1], words), "from_end": row[2]} if row else None


def _around(text: str, words: str) -> str:
	at = text.casefold().find(words)  # a letter or two off after a letter that folds into two, like ß
	start, end = max(0, at - BEFORE), at + len(words) + AFTER
	line = " ".join(text[start:end].split())
	return f"{'…' if start else ''}{line}{'…' if end < len(text) else ''}"
