"""The tables behind Inbox and what apps see of them. transcript/actions.py writes them.

This imports nothing from BT, because the store and the change feed both need it.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from typing import Any

SCHEMA = """
-- A conversation that BT opened with a proposal, its first turn.
CREATE TABLE IF NOT EXISTS pitches (
	id TEXT PRIMARY KEY REFERENCES sessions(id),
	revision INTEGER NOT NULL,
	provider TEXT NOT NULL,      -- who asks: 'bt', 'mcp' for an outside agent, or 'job' for delegated work
	title TEXT NOT NULL,
	turn_id TEXT,                -- the Inbox message that shows its actions; NULL until that is posted
	reported REAL,               -- when Inbox last said what became of them
	created_at REAL NOT NULL
);

-- One change the owner can approve or decline.
CREATE TABLE IF NOT EXISTS actions (
	id TEXT PRIMARY KEY,         -- also the idempotency key at its destination
	pitch_id TEXT NOT NULL REFERENCES pitches(id),
	branch_id TEXT NOT NULL DEFAULT 'main',
	group_name TEXT NOT NULL,    -- '' when the pitch has no groups
	position INTEGER NOT NULL,
	kind TEXT NOT NULL,
	arguments TEXT NOT NULL,     -- JSON; stays on the server
	summary TEXT NOT NULL,
	source_revision TEXT,        -- what the proposal was based on; NULL when that isn't known
	state TEXT NOT NULL,         -- a key of transcript/actions.py's NEXT
	outcome TEXT,                -- why it's in this state, for the owner
	revision INTEGER NOT NULL,
	created_at REAL NOT NULL,
	updated_at REAL NOT NULL,
	job_id TEXT                  -- the delegated job that asked for it
);

-- Actions of another conversation's pitch: those a copy took over from its source, and those asked for from here.
CREATE TABLE IF NOT EXISTS action_links (
	session_id TEXT NOT NULL REFERENCES sessions(id),
	action_id TEXT NOT NULL REFERENCES actions(id),
	branch_id TEXT NOT NULL,
	PRIMARY KEY (session_id, action_id)
);

CREATE INDEX IF NOT EXISTS idx_actions_pitch ON actions(pitch_id, position);
CREATE INDEX IF NOT EXISTS idx_actions_state ON actions(state);
"""

# For list_sessions: a pitch is in Inbox only, until the owner replies.
IN_CHAT = """(NOT EXISTS (SELECT 1 FROM pitches WHERE id = s.id)
	OR EXISTS (SELECT 1 FROM turns WHERE session_id = s.id AND role = 'user'))"""


def load_pitch(conn: sqlite3.Connection, pitch_id: str) -> dict[str, Any] | None:
	return row(
		conn,
		"""SELECT id, provider, title, created_at, turn_id,
			(SELECT text FROM turns WHERE session_id = p.id ORDER BY ts, rowid LIMIT 1) AS text
			FROM pitches p WHERE id = ?""", pitch_id,
	)


def load_action(conn: sqlite3.Connection, action_id: str) -> dict[str, Any] | None:
	found = row(
		conn,
		"""SELECT id, pitch_id, branch_id, group_name AS "group", position, kind, summary, state, outcome,
			job_id, created_at, updated_at, arguments FROM actions WHERE id = ?""", action_id,
	)
	return _with_detail(found) if found else None


def _with_detail(action: dict[str, Any]) -> dict[str, Any]:
	"""Without its arguments. `detail` is what the summary can't say, for whoever has to read it before a decision."""
	shown = {name: value for name, value in action.items() if name not in ("arguments", "opens", "asked_by", "asked_at")}
	text = _DETAILS.get(action["kind"])
	return shown | {"detail": text(json.loads(action["arguments"])) if text else None}


def skill_text(arguments: dict[str, Any]) -> str:
	return f"When to use it: {arguments['description']}\n\n{arguments['body']}"


def deletion_text(arguments: dict[str, Any]) -> str:
	return f"In its folder when BT first asked:\n\n{arguments['files'] or 'Nothing.'}"


def schedule_text(arguments: dict[str, Any]) -> str:
	return (
		f"{arguments['name']}\n{arguments['when']}. {arguments['starts']}\n\n"
		f"What BT does: {arguments['instruction']}\n\nWhen it posts: {arguments['posts_when']}"
	)


_DETAILS: dict[str, Callable[[dict[str, Any]], str]] = {
	"install_skill": skill_text, "delete_skill": deletion_text, "save_schedule": schedule_text,
}
_DRAFTS = ("install_skill", "save_schedule")


def linked(
	conn: sqlite3.Connection, session_id: str, readable: Callable[[dict[str, Any]], bool] = lambda _: True
) -> list[dict[str, Any]]:
	"""Every action a conversation is linked to: its own, its jobs' and those it was copied with. Oldest first.

	The newest readable draft of a skill or a schedule has its text, unless the conversation opens with it.
	"""
	cursor = conn.execute(
		"""SELECT a.id, a.kind, a.summary, a.state, a.outcome, a.arguments, a.pitch_id = ?1 AND a.position = 0 AS opens,
			a.job_id AS asked_by, a.created_at AS asked_at,
			COALESCE(l.branch_id, CASE WHEN a.pitch_id = ?1 THEN a.branch_id ELSE j.branch_id END) AS branch_id
			FROM actions a LEFT JOIN jobs j ON j.id = a.job_id
			LEFT JOIN action_links l ON l.action_id = a.id AND l.session_id = ?1
			WHERE a.pitch_id = ?1 OR j.session_id = ?1 OR l.session_id = ?1 ORDER BY a.created_at, a.rowid""", (session_id,),
	)
	names = [column[0] for column in cursor.description]
	found = [each for each in (dict(zip(names, values)) for values in cursor.fetchall()) if readable(each)]
	newest = {(each["kind"], json.loads(each["arguments"])["name"].casefold()): each["id"] for each in found if each["kind"] in _DRAFTS}
	return [
		_with_detail(each) | ({} if each["id"] in newest.values() and not each["opens"] else {"detail": None}) for each in found
	]


def link(conn: sqlite3.Connection, session_id: str, actions: list[dict[str, Any]]) -> None:
	conn.executemany(
		"INSERT INTO action_links (session_id, action_id, branch_id) VALUES (?, ?, ?)",
		[(session_id, each["id"], each["branch_id"]) for each in actions],
	)


def row(conn: sqlite3.Connection, sql: str, *args: Any) -> dict[str, Any] | None:
	cursor = conn.execute(sql, args)
	found = cursor.fetchone()
	return dict(zip((column[0] for column in cursor.description), found)) if found else None
