"""The table of jobs and what apps see of it. transcript/jobs.py writes it.

This imports only its sibling pitches.py, because the store and the change feed both need it.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from bt.transcript.pitches import row

SCHEMA = """
-- Work the owner handed to Firefly, scheduled checks, and replies in Inbox. Its actions carry its id.
CREATE TABLE IF NOT EXISTS jobs (
	id TEXT PRIMARY KEY,
	kind TEXT NOT NULL DEFAULT 'delegated',  -- a key of transcript/jobs.py's KINDS
	session_id TEXT NOT NULL REFERENCES sessions(id),
	branch_id TEXT NOT NULL,
	turn_id TEXT NOT NULL REFERENCES turns(id),  -- the last message it may read
	instruction TEXT NOT NULL,
	provider TEXT NOT NULL,      -- the one asked for, then the one that ran last
	mac_profile TEXT,            -- the Mac it needs; NULL when it needs none
	state TEXT NOT NULL,         -- a key of transcript/jobs.py's NEXT
	reason TEXT,                 -- why it is paused or needs review, for the owner
	outcome TEXT,                -- how it ended, for the owner
	answer TEXT,                 -- what the provider said when it last finished
	seen_actions INTEGER NOT NULL,  -- transcript/jobs.py's actions_seen() then; -1 until an attempt finishes
	cancel_requested INTEGER NOT NULL DEFAULT 0,
	result_turn_id TEXT REFERENCES turns(id),
	steps INTEGER NOT NULL DEFAULT 0,
	last_tool TEXT,
	step_log TEXT NOT NULL DEFAULT '[]',  -- each step as JSON: its tool, whether it worked, the action it asked for
	decides_upto REAL,           -- a reply may decide only requests from before this
	silent INTEGER NOT NULL DEFAULT 0,  -- it ended with nothing to say, so it has no result turn
	schedule_id TEXT,            -- what started a check; the schedule may be gone
	attempts INTEGER NOT NULL DEFAULT 0,  -- provider turns it started
	told_waiting INTEGER NOT NULL DEFAULT 0,  -- Inbox already says that this check can't run yet
	revision INTEGER NOT NULL,
	created_at REAL NOT NULL,
	updated_at REAL NOT NULL
);
"""


def load_job(conn: sqlite3.Connection, job_id: str) -> dict[str, Any] | None:
	return row(
		conn,
		"""SELECT id, session_id, branch_id, turn_id, instruction, provider, mac_profile, state, reason, outcome,
			cancel_requested, result_turn_id, steps, last_tool, kind, silent, schedule_id, created_at, updated_at FROM jobs WHERE id = ?""", job_id,
	)
