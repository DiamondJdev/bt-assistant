"""The tables behind Inbox and what apps see of them. transcript/actions.py writes them.

This imports nothing from BT, because the store and the change feed both need it.
"""

from __future__ import annotations

import sqlite3
from typing import Any

SCHEMA = """
-- A conversation that BT opened with a proposal, its first turn.
CREATE TABLE IF NOT EXISTS pitches (
	id TEXT PRIMARY KEY REFERENCES sessions(id),
	revision INTEGER NOT NULL,
	provider TEXT NOT NULL,      -- who asks: 'bt', or 'mcp' for an outside agent
	title TEXT NOT NULL,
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
	updated_at REAL NOT NULL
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
		"""SELECT id, provider, title, created_at,
			(SELECT text FROM turns WHERE session_id = p.id ORDER BY ts, rowid LIMIT 1) AS text
			FROM pitches p WHERE id = ?""", pitch_id,
	)


def load_action(conn: sqlite3.Connection, action_id: str) -> dict[str, Any] | None:
	return row(
		conn,
		"""SELECT id, pitch_id, branch_id, group_name AS "group", position, kind, summary, state, outcome,
			created_at, updated_at FROM actions WHERE id = ?""", action_id,
	)


def row(conn: sqlite3.Connection, sql: str, *args: Any) -> dict[str, Any] | None:
	cursor = conn.execute(sql, args)
	found = cursor.fetchone()
	return dict(zip((column[0] for column in cursor.description), found)) if found else None
