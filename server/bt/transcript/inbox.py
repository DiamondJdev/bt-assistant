"""Inbox: the one conversation that never ends. BT's requests appear in it as messages.

This imports only its siblings branches.py, changes.py and pitches.py, because the store opens it. Every function
takes a connection and belongs inside a transaction.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid
from collections.abc import Collection
from typing import Any

from bt.transcript import branches, changes
from bt.transcript.branches import MAIN_BRANCH, PATH

INBOX = "inbox"  # its session id
OPENING = "This is where I write to you when something I check is worth it."

SCHEMA = """
-- Every Inbox message again, for searching by word stem. By turn_id, because a turn's rowid can change.
CREATE VIRTUAL TABLE IF NOT EXISTS inbox_search USING fts5(turn_id UNINDEXED, text, tokenize='porter unicode61');
"""
FOUND = 8
_WORDS = re.compile(r"\w+")
_HERE = {"session": INBOX, "branch": MAIN_BRANCH}


def post(
	conn: sqlite3.Connection, text: str, *, role: str = "bt", input_mode: str | None = None, compute: str | None = None,
	quoted_turn_id: str | None = None, steps: tuple[dict[str, Any], ...] = (), ts: float | None = None,
) -> str:
	"""Adds a message and returns its turn id. Everything in Inbox is written here."""
	turn_id, now = str(uuid.uuid4()), time.time() if ts is None else ts
	conn.execute("INSERT OR IGNORE INTO sessions (id, started_at) VALUES (?, ?)", (INBOX, now))
	conn.execute(
		"""INSERT INTO turns (id, session_id, ts, role, text, input_mode, compute, steps, quoted_turn_id)
			VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
		(turn_id, INBOX, now, role, text, input_mode, compute, json.dumps(steps) if steps else None, quoted_turn_id),
	)
	conn.execute("INSERT INTO inbox_search (turn_id, text) VALUES (?, ?)", (turn_id, text))
	changes.record(conn, "branch", changes.branch_key(INBOX), branches.revision(conn, INBOX, MAIN_BRANCH))
	return turn_id


def newest(conn: sqlite3.Connection) -> str | None:
	"""The last message on either side. None while there is no conversation yet."""
	found = conn.execute(
		"SELECT id FROM turns WHERE session_id = ? AND branch_id = ? ORDER BY ts DESC, rowid DESC LIMIT 1", (INBOX, MAIN_BRANCH)
	).fetchone()
	return found[0] if found else None


def sent_at(conn: sqlite3.Connection, turn_id: str) -> float | None:
	"""When an Inbox message was posted. None if it isn't one."""
	found = conn.execute("SELECT ts FROM turns WHERE id = ? AND session_id = ?", (turn_id, INBOX)).fetchone()
	return found[0] if found else None


def search(conn: sqlite3.Connection, words: str, leave_out: Collection[str] = ()) -> list[dict[str, Any]]:
	"""The messages that fit best with any of the words, each with its position and, for the owner's, what BT said next."""
	wanted = " OR ".join(f'"{word}"' for word in _WORDS.findall(words))
	if not wanted:
		return []
	hits = conn.execute(
		"""SELECT turn_id FROM inbox_search WHERE text MATCH ? AND turn_id NOT IN (SELECT value FROM json_each(?))
			ORDER BY bm25(inbox_search), rowid LIMIT ?""", (wanted, json.dumps(list(leave_out)), FOUND),
	).fetchall()
	found = {row[0]: row[1:] for row in conn.execute(
		f"""{PATH} SELECT id, at, ts, role, text, CASE role WHEN 'user' THEN
				(SELECT text FROM path later WHERE later.at > path.at AND later.role = 'bt' ORDER BY later.at LIMIT 1) END
			FROM path WHERE id IN (SELECT value FROM json_each(:hits))""", _HERE | {"hits": json.dumps([hit[0] for hit in hits])},
	)}
	return [dict(zip(("at", "ts", "role", "text", "answer"), found[turn_id])) for (turn_id,) in hits]


# -- requests --


def open_requests(conn: sqlite3.Connection) -> list[dict[str, Any]]:
	"""What waits for the owner's yes or no and has been asked in Inbox, oldest first. `ref` is its short name for a model.

	A reply makes its request before its message shows it, so `asked_at` is the later of the two.
	"""
	rows = conn.execute(
		"""SELECT substr(a.id, 1, 8), a.id, a.revision, a.kind, a.job_id, a.summary, MAX(a.created_at, t.ts), p.turn_id
			FROM actions a JOIN pitches p ON p.id = a.pitch_id JOIN turns t ON t.id = p.turn_id
			WHERE a.state = 'proposed' ORDER BY a.created_at, a.rowid"""
	)
	return [dict(zip(("ref", "id", "revision", "kind", "job_id", "summary", "asked_at", "turn_id"), row)) for row in rows]


def is_inbox_job(conn: sqlite3.Connection, job_id: str | None) -> bool:
	"""Its message carries what it asks for, so that waits for the message."""
	return conn.execute("SELECT 1 FROM jobs WHERE id = ? AND session_id = ?", (job_id, INBOX)).fetchone() is not None


def carry(conn: sqlite3.Connection, pitch_id: str, turn_id: str) -> None:
	"""Shows a pitch's actions under an Inbox message."""
	[revision] = conn.execute(
		"UPDATE pitches SET turn_id = ?, revision = revision + 1 WHERE id = ? RETURNING revision", (turn_id, pitch_id)
	).fetchone()
	changes.record(conn, "pitch", pitch_id, revision)


def carry_all(conn: sqlite3.Connection, job_id: str, turn_id: str) -> None:
	"""Everything an Inbox job asked for goes with its message."""
	for (pitch_id,) in conn.execute(
		"SELECT DISTINCT p.id FROM pitches p JOIN actions a ON a.pitch_id = p.id WHERE a.job_id = ? AND p.turn_id IS NULL", (job_id,)
	).fetchall():
		carry(conn, pitch_id, turn_id)


# -- when the database opens --


def catch_up(conn: sqlite3.Connection) -> None:
	"""Gives every request its message and every message its place in the search, if another version wrote it without."""
	conn.execute(
		"""INSERT INTO inbox_search (turn_id, text) SELECT id, text FROM turns
			WHERE session_id = ? AND id NOT IN (SELECT turn_id FROM inbox_search)""", (INBOX,),
	)
	for pitch_id, text, made, job_id, result in conn.execute(
		"""SELECT p.id, COALESCE((SELECT text FROM turns WHERE session_id = p.id ORDER BY ts, rowid LIMIT 1), p.title),
			p.created_at, j.id, j.result_turn_id FROM pitches p
			LEFT JOIN jobs j ON j.session_id = ? AND j.id = (SELECT job_id FROM actions WHERE pitch_id = p.id LIMIT 1)
			WHERE p.turn_id IS NULL ORDER BY p.created_at, p.rowid""", (INBOX,),
	).fetchall():
		if job_id and not result:
			continue  # its message is still to come
		carry(conn, pitch_id, result or post(conn, text, ts=made))
		# The owner has seen what became of it in the older Inbox.
		conn.execute("UPDATE pitches SET reported = ? WHERE id = ? AND reported IS NULL", (time.time(), pitch_id))
