"""The table of schedules and what apps see of it. transcript/schedules.py writes it.

This imports only its sibling pitches.py, because the store and the change feed both need it.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from bt.transcript.pitches import row

SCHEMA = """
-- Something BT does by itself, which the owner accepted in Inbox. Each run is a job with its id.
CREATE TABLE IF NOT EXISTS schedules (
	id TEXT PRIMARY KEY,         -- of the action that asked for it, so accepting that twice makes one
	name TEXT NOT NULL UNIQUE COLLATE NOCASE,
	instruction TEXT NOT NULL,
	posts_when TEXT NOT NULL,    -- what is worth a message, for the owner and the model
	provider TEXT NOT NULL,
	timing TEXT NOT NULL,        -- transcript/schedule_timing.py's JSON
	paused INTEGER NOT NULL DEFAULT 0,
	next_run REAL NOT NULL,      -- means nothing while paused
	last_job_id TEXT,            -- jobs may be gone, so no foreign key
	revision INTEGER NOT NULL,
	created_at REAL NOT NULL,
	updated_at REAL NOT NULL
);
"""


def load_schedule(conn: sqlite3.Connection, schedule_id: str) -> dict[str, Any] | None:
	found = row(
		conn,
		"""SELECT id, name, instruction, posts_when, provider, timing, paused, next_run, last_job_id, created_at, updated_at
			FROM schedules WHERE id = ?""", schedule_id,
	)
	return found | {"timing": json.loads(found["timing"])} if found else None


def name_of(conn: sqlite3.Connection, schedule_id: str | None) -> str | None:
	found = conn.execute("SELECT name FROM schedules WHERE id = ?", (schedule_id,)).fetchone()
	return found[0] if found else None
