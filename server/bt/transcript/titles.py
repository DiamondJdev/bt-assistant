"""A conversation's title, which is its label. Until it has one, the list shows its first words."""

from __future__ import annotations

import sqlite3

from bt.transcript import changes
from bt.transcript.direct import not_inbox

LONGEST = 80


# Call inside a transaction. False if there is no such conversation, or it was named and `only_unnamed` is set.
def set_title(conn: sqlite3.Connection, session_id: str, title: str, *, only_unnamed: bool = False) -> bool:
	not_inbox(session_id)
	unnamed = " AND label IS NULL" if only_unnamed else ""
	if not conn.execute(f"UPDATE sessions SET label = ? WHERE id = ?{unnamed}", (title, session_id)).rowcount:
		return False
	held = conn.execute("SELECT revision FROM changes WHERE kind = 'chat' AND object_id = ?", (session_id,)).fetchone()
	changes.record(conn, "chat", session_id, (held[0] if held else 0) + 1)
	return True
