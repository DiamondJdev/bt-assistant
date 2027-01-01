"""The change feed: one row per shared object with its revision and the number of its latest change.

A client asks for everything after the last number it applied. Numbers only increase. The epoch names
this database's history; a restored backup gets a new one, so no client trusts a number from the old history.
"""

from __future__ import annotations

import sqlite3
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from bt.transcript import branches, job_table, pitches, schedule_table
from bt.transcript.branches import MAIN_BRANCH

PAGE = 200

SCHEMA = """
CREATE TABLE IF NOT EXISTS feed (
	one INTEGER PRIMARY KEY CHECK (one = 1),
	epoch TEXT,                  -- NULL in a backup, so opening a restored one makes a new epoch
	seq INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS changes (
	kind TEXT NOT NULL,          -- a key of LOADERS
	object_id TEXT NOT NULL,
	revision INTEGER NOT NULL,
	seq INTEGER NOT NULL UNIQUE,
	deleted INTEGER NOT NULL,
	PRIMARY KEY (kind, object_id)
);
"""

Loader = Callable[[sqlite3.Connection, str], dict[str, Any] | None]


@dataclass(frozen=True)
class Page:
	epoch: str
	seq: int  # ask for changes after this next
	reset: bool  # the client's number was from another history: drop everything held before this page
	more: bool
	entries: tuple[dict[str, Any], ...]


def branch_key(session_id: str, branch_id: str = MAIN_BRANCH) -> str:
	return f"{session_id}/{branch_id}"


def _load_branch(conn: sqlite3.Connection, key: str) -> dict[str, Any]:
	session_id, _, branch_id = key.rpartition("/")
	revision = branches.revision(conn, session_id, branch_id)
	return {"session_id": session_id, "branch_id": branch_id, "revision": revision}


# Leaves out the queued arguments, which stay on the server.
def _load_request(conn: sqlite3.Connection, request_id: str) -> dict[str, Any] | None:
	cursor = conn.execute(
		"SELECT id, conversation_id, provider, kind, summary, status, decision, created_at FROM requests WHERE id = ?",
		(request_id,),
	)
	row = cursor.fetchone()
	return dict(zip((column[0] for column in cursor.description), row)) if row else None


# A chat that has a title. An older server may have deleted it without saying so here.
def _load_chat(conn: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
	row = conn.execute("SELECT label FROM sessions WHERE id = ?", (session_id,)).fetchone()
	return {"title": row[0]} if row else None


# A new kind of shared object adds its loader here and calls record() wherever it is written.
LOADERS: dict[str, Loader] = {
	"branch": _load_branch,
	"chat": _load_chat,
	"request": _load_request,
	"pitch": pitches.load_pitch,
	"action": pitches.load_action,
	"job": job_table.load_job,
	"schedule": schedule_table.load_schedule,
}


# Call inside the transaction that changes the object.
def record(conn: sqlite3.Connection, kind: str, object_id: str, revision: int, *, deleted: bool = False) -> None:
	seq = conn.execute("UPDATE feed SET seq = seq + 1 RETURNING seq").fetchone()[0]
	conn.execute(
		"""INSERT INTO changes (kind, object_id, revision, seq, deleted) VALUES (?, ?, ?, ?, ?)
			ON CONFLICT (kind, object_id) DO UPDATE SET revision = excluded.revision, seq = excluded.seq,
			deleted = excluded.deleted""",
		(kind, object_id, revision, seq, deleted),
	)


def head(conn: sqlite3.Connection) -> int:
	return conn.execute("SELECT seq FROM feed").fetchone()[0]


# Changes after `after`, oldest first, each with the object's current state. Call inside a transaction.
def page(conn: sqlite3.Connection, epoch: str, after: int, *, limit: int = PAGE) -> Page:
	current, seq = conn.execute("SELECT epoch, seq FROM feed").fetchone()
	reset = epoch != current or after > seq
	rows = conn.execute(
		"SELECT kind, object_id, revision, deleted, seq FROM changes WHERE seq > ? ORDER BY seq LIMIT ?",
		(0 if reset else after, limit + 1),
	).fetchall()
	shown = rows[:limit]
	entries = tuple(
		{
			"kind": kind, "id": object_id, "revision": revision, "deleted": bool(deleted),
			"state": None if deleted else LOADERS[kind](conn, object_id),
		}
		for kind, object_id, revision, deleted, _ in shown
		if kind in LOADERS  # a newer server wrote the others, and this one was rolled back
	)
	return Page(current, shown[-1][4] if shown else seq, reset, len(rows) > limit, entries)


# Runs when the database opens. An older server writes turns and requests without recording them, so this
# records whatever the feed is missing, which for a database from before the feed is everything.
def open_feed(conn: sqlite3.Connection) -> None:
	conn.executescript(SCHEMA)
	conn.execute("INSERT OR IGNORE INTO feed (one, epoch, seq) VALUES (1, NULL, 0)")
	conn.execute("UPDATE feed SET epoch = ? WHERE epoch IS NULL", (str(uuid.uuid4()),))
	missed = conn.execute(
		"""SELECT o.kind, o.id, o.revision FROM (
			SELECT 'branch' AS kind, s.id || '/' || ?1 AS id, COUNT(t.id) AS revision, s.started_at AS made
			FROM sessions s LEFT JOIN turns t ON t.session_id = s.id AND t.branch_id = ?1 GROUP BY s.id
			UNION ALL SELECT 'request', id, CASE status WHEN 'pending' THEN 1 ELSE 2 END, created_at FROM requests
			UNION ALL SELECT 'pitch', id, revision, created_at FROM pitches
			UNION ALL SELECT 'action', id, revision, created_at FROM actions
			UNION ALL SELECT 'job', id, revision, created_at FROM jobs
			UNION ALL SELECT 'schedule', id, revision, created_at FROM schedules
		) o LEFT JOIN changes c ON c.kind = o.kind AND c.object_id = o.id
		WHERE c.revision IS NOT o.revision ORDER BY o.made""", (MAIN_BRANCH,),
	).fetchall()
	for kind, object_id, revision in missed:
		record(conn, kind, object_id, revision)
	for session_id, branch_id in conn.execute("SELECT session_id, branch_id FROM branches ORDER BY created_at").fetchall():
		key, revision = branch_key(session_id, branch_id), branches.revision(conn, session_id, branch_id)
		held = conn.execute("SELECT revision FROM changes WHERE kind = 'branch' AND object_id = ?", (key,)).fetchone()
		if held != (revision,):
			record(conn, "branch", key, revision)
