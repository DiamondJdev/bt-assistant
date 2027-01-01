"""Inbox's one conversation with BT. It never ends, and the owner doesn't see it among the chats."""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from collections.abc import Sequence
from typing import Any

from bt.transcript import branches, changes
from bt.transcript.branches import MAIN_BRANCH

INBOX = "inbox"  # its session id
OPENING = "This is where I write to you when something I check is worth it."


def post(conn: sqlite3.Connection, text: str, *, compute: str | None = None, steps: Sequence[dict[str, Any]] = ()) -> str:
	"""Writes BT's next message and returns its id. Nothing else writes BT's messages here. Call inside a transaction."""
	turn_id, now = str(uuid.uuid4()), time.time()
	conn.execute("INSERT OR IGNORE INTO sessions (id, started_at, label) VALUES (?, ?, 'Inbox')", (INBOX, now))
	conn.execute(
		"INSERT INTO turns (id, session_id, ts, role, text, compute, steps) VALUES (?, ?, ?, 'bt', ?, ?, ?)",
		(turn_id, INBOX, now, text, compute, json.dumps(list(steps)) if steps else None),
	)
	changes.record(conn, "branch", changes.branch_key(INBOX), branches.revision(conn, INBOX, MAIN_BRANCH))
	return turn_id


def newest(conn: sqlite3.Connection) -> str | None:
	"""The last message on either side. None while there is no conversation yet."""
	found = conn.execute(
		"SELECT id FROM turns WHERE session_id = ? AND branch_id = ? ORDER BY ts DESC, rowid DESC LIMIT 1", (INBOX, MAIN_BRANCH)
	).fetchone()
	return found[0] if found else None
