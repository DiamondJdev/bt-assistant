"""Alternate versions of one conversation.

A branch starts after its fork turn and holds only its own turns. Its path is everything before that point,
which it shares with the branch it came from, then its own turns. Positions count along the path from 1, so a
turn's position never changes. Every function here runs inside a transaction.
"""

from __future__ import annotations

import sqlite3
import time
import uuid

from bt.transcript import pitches

MAIN_BRANCH = "main"  # every conversation's first branch; it has no row in `branches`

SCHEMA = """
CREATE TABLE IF NOT EXISTS branches (
	session_id TEXT NOT NULL REFERENCES sessions(id),
	branch_id TEXT NOT NULL,
	fork_turn_id TEXT REFERENCES turns(id),  -- NULL when it starts before the first message
	created_at REAL NOT NULL,
	PRIMARY KEY (session_id, branch_id)
);
"""

# Start a query with this and read from `path`, whose `at` is each turn's position. Takes :session and :branch.
PATH = """WITH RECURSIVE line(branch_id, ts, pos, depth) AS (
	SELECT :branch, NULL, NULL, 0
	UNION ALL
	SELECT f.branch_id, f.ts, f.rowid, line.depth + 1 FROM line
		JOIN branches b ON b.session_id = :session AND b.branch_id = line.branch_id
		JOIN turns f ON f.id = b.fork_turn_id
), path AS (
	SELECT t.*, ROW_NUMBER() OVER (ORDER BY line.depth DESC, t.ts, t.rowid) AS at
	FROM line JOIN turns t ON t.session_id = :session AND t.branch_id = line.branch_id
	WHERE line.pos IS NULL OR (t.ts, t.rowid) <= (line.ts, line.pos)
)
"""


def exists(conn: sqlite3.Connection, session_id: str, branch_id: str) -> bool:
	return branch_id == MAIN_BRANCH or conn.execute(
		"SELECT 1 FROM branches WHERE session_id = ? AND branch_id = ?", (session_id, branch_id)
	).fetchone() is not None


# The branch the last message went to. Web chat and voice continue on it.
def active(conn: sqlite3.Connection, session_id: str) -> str:
	row = conn.execute("SELECT active_branch FROM sessions WHERE id = ?", (session_id,)).fetchone()
	return row[0] if row else MAIN_BRANCH


def activate(conn: sqlite3.Connection, session_id: str, branch_id: str) -> None:
	conn.execute("UPDATE sessions SET active_branch = ? WHERE id = ?", (branch_id, session_id))


def create(conn: sqlite3.Connection, session_id: str, branch_id: str, fork_turn_id: str | None) -> None:
	conn.execute("INSERT INTO branches VALUES (?, ?, ?, ?)", (session_id, branch_id, fork_turn_id, time.time()))


def revision(conn: sqlite3.Connection, session_id: str, branch_id: str) -> int:
	asked = {"session": session_id, "branch": branch_id}
	return conn.execute(f"{PATH} SELECT COUNT(*) FROM path", asked).fetchone()[0]


def position(conn: sqlite3.Connection, session_id: str, branch_id: str, turn_id: str) -> int | None:
	asked = {"session": session_id, "branch": branch_id, "turn": turn_id}
	row = conn.execute(f"{PATH} SELECT at FROM path WHERE id = :turn", asked).fetchone()
	return row[0] if row else None


def alternatives(conn: sqlite3.Connection, session_id: str, branch_id: str) -> dict[str, tuple[str, ...]]:
	"""For each turn on the path that has other versions, every version's branch, oldest first, its own included."""
	forks: dict[str | None, tuple[str, ...]] = {}
	for branch, turn in conn.execute(
		"SELECT branch_id, fork_turn_id FROM branches WHERE session_id = ? ORDER BY created_at, rowid", (session_id,)
	):
		forks = {**forks, turn: (*forks.get(turn, ()), branch)}
	if not forks:
		return {}
	asked = {"session": session_id, "branch": branch_id}
	path = conn.execute(f"{PATH} SELECT id, branch_id FROM path ORDER BY at", asked).fetchall()
	# A fork always replaces a message, so the branch it left goes on after the fork turn too.
	before = [(None, MAIN_BRANCH), *path]
	return {turn: (origin, *forks[last]) for (last, origin), (turn, _) in zip(before, path) if last in forks}


def copy(conn: sqlite3.Connection, session_id: str, branch_id: str, turn_id: str) -> str | None:
	"""Make a conversation of the path up to a turn. None if the turn isn't on it."""
	at = position(conn, session_id, branch_id, turn_id)
	if at is None:
		return None
	from bt.transcript import attachments  # it reads paths, so it imports this module

	target = str(uuid.uuid4())
	conn.execute(
		"""INSERT INTO sessions (id, started_at, label, provider)
			SELECT ?, ?, COALESCE(label, (SELECT substr(text, 1, 80) FROM turns WHERE session_id = s.id
				ORDER BY ts, rowid LIMIT 1)) || ' (fork)', provider FROM sessions s WHERE id = ?""",
		(target, time.time(), session_id),
	)
	rows = conn.execute(
		f"{PATH} SELECT id, MAX(ts) OVER (ORDER BY at), role, text, input_mode, compute, context, steps FROM path WHERE at <= :at ORDER BY at",
		{"session": session_id, "branch": branch_id, "at": at},
	).fetchall()
	made = [str(uuid.uuid4()) for _ in rows]
	conn.executemany(
		"""INSERT INTO turns (id, session_id, ts, role, text, input_mode, compute, context, steps)
			VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
		[(new, target, *row[1:]) for new, row in zip(made, rows)],
	)
	# The copy has one branch, so what happened along the copied path belongs to that one.
	inherited = {row[0] for row in conn.execute(f"{PATH} SELECT DISTINCT branch_id FROM path", {"session": session_id, "branch": branch_id})}
	pitches.link(conn, target, [
		{**each, "branch_id": MAIN_BRANCH if each["branch_id"] in inherited else each["branch_id"]}
		for each in pitches.linked(conn, session_id)
	])
	attachments.copy(conn, [(row[0], new) for new, row in zip(made, rows)], target)
	return target
