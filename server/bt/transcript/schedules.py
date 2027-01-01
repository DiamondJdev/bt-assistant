"""Schedules: what BT does by itself, and when. bt/scheduler.py looks for the ones that are due.

Every function that takes a connection belongs inside a transaction.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import dataclass
from typing import Any

from bt.transcript import changes, jobs
from bt.transcript.schedule_timing import Timing, from_json
from bt.transcript.store import TranscriptStore

STATES = ("on", "paused", "deleted")
ABSENT = "absent"  # the revision of a name that no schedule has


@dataclass(frozen=True)
class Definition:
	"""What the owner accepts. The rest of a schedule is how far it is."""

	name: str  # of one schedule, whatever its case
	instruction: str
	posts_when: str
	provider: str
	timing: Timing

	def task(self) -> str:
		return f"{self.instruction}\n\nWhen to post: {self.posts_when}"

	def revision(self) -> str:
		words = [self.name, self.instruction, self.posts_when, self.provider, self.timing.to_json()]
		return hashlib.sha256(json.dumps(words, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True)
class Schedule:
	id: str
	definition: Definition
	paused: bool
	next_run: float
	last_job_id: str | None
	revision: int  # in the change feed


_SELECT = "SELECT id, name, instruction, posts_when, provider, timing, paused, next_run, last_job_id, revision FROM schedules"


def _schedule(row: tuple[Any, ...]) -> Schedule:
	schedule_id, *words, timing, paused, next_run, last_job_id, revision = row
	return Schedule(schedule_id, Definition(*words, from_json(json.loads(timing))), bool(paused), next_run, last_job_id, revision)


def find(conn: sqlite3.Connection, schedule_id: str) -> Schedule | None:
	row = conn.execute(f"{_SELECT} WHERE id = ?", (schedule_id,)).fetchone()
	return _schedule(row) if row else None


def named(conn: sqlite3.Connection, name: str) -> Schedule | None:
	row = conn.execute(f"{_SELECT} WHERE name = ?", (name,)).fetchone()
	return _schedule(row) if row else None


def listed(conn: sqlite3.Connection) -> list[Schedule]:
	return [_schedule(row) for row in conn.execute(f"{_SELECT} ORDER BY name").fetchall()]


def due(store: TranscriptStore, now: float) -> list[str]:
	with store.transaction() as conn:
		return [row[0] for row in conn.execute("SELECT id FROM schedules WHERE NOT paused AND next_run <= ? ORDER BY next_run, id", (now,))]


def run_due(conn: sqlite3.Connection, schedule_id: str, now: float) -> None:
	"""Starts its check if it's still due, and moves its next run on with it. One whose last check isn't over stays due."""
	schedule = find(conn, schedule_id)
	if schedule is None or schedule.paused or schedule.next_run > now or _is_open(conn, schedule):
		return
	wanted, job_id = schedule.definition, schedule.last_job_id
	if wanted.timing.still_starts(now):
		job_id = jobs.check(conn, wanted.task(), wanted.provider, schedule_id=schedule.id)
	_write(conn, schedule, next_run=wanted.timing.next_run(now, schedule.next_run), last_job_id=job_id)


def _is_open(conn: sqlite3.Connection, schedule: Schedule) -> bool:
	row = conn.execute("SELECT state FROM jobs WHERE id = ?", (schedule.last_job_id,)).fetchone()
	return row is not None and row[0] in jobs.OPEN


def _waiting(conn: sqlite3.Connection, schedule: Schedule) -> jobs.Job | None:
	"""Its last check, if that is open and no provider is on it."""
	if not _is_open(conn, schedule):
		return None
	job = jobs.find(conn, schedule.last_job_id)
	return job if job.state in ("queued", "paused") else None


def accept(conn: sqlite3.Connection, schedule_id: str, definition: Definition, now: float) -> None:
	"""Makes the schedule, or changes the one of that name. It stays paused if it was."""
	timing = json.dumps(definition.timing.to_json())
	schedule = named(conn, definition.name)
	if schedule is None:
		conn.execute(
			"""INSERT INTO schedules (id, name, instruction, posts_when, provider, timing, next_run, revision, created_at, updated_at)
				VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
			(
				schedule_id, definition.name, definition.instruction, definition.posts_when, definition.provider, timing,
				definition.timing.next_run(now), now, now,
			),
		)
		changes.record(conn, "schedule", schedule_id, 1)
		return
	if waiting := _waiting(conn, schedule):
		jobs.reword(conn, waiting, definition.task())
	same = schedule.definition.timing == definition.timing
	_write(
		conn, schedule, instruction=definition.instruction, posts_when=definition.posts_when, provider=definition.provider,
		timing=timing, next_run=schedule.next_run if same else definition.timing.next_run(now),
	)


def set_state(conn: sqlite3.Connection, schedule: Schedule, state: str, now: float) -> Schedule | None:
	"""`state` is one of STATES. Returns it as it is now, or None once deleted. Doesn't stop a check that is going."""
	if state == "deleted":
		if waiting := _waiting(conn, schedule):
			jobs.cancel(conn, waiting.id, waiting.revision)
		conn.execute("DELETE FROM schedules WHERE id = ?", (schedule.id,))
		changes.record(conn, "schedule", schedule.id, schedule.revision + 1, deleted=True)
		return None
	if schedule.paused == (state == "paused"):
		return schedule
	# Counted from now, so that what it missed while it was paused doesn't start at once.
	next_run = schedule.next_run if state == "paused" else schedule.definition.timing.next_run(now)
	_write(conn, schedule, paused=int(state == "paused"), next_run=next_run)
	return find(conn, schedule.id)


def _write(conn: sqlite3.Connection, schedule: Schedule, **fields: Any) -> None:
	columns = "".join(f"{name} = ?, " for name in fields)
	conn.execute(
		f"UPDATE schedules SET {columns}revision = ?, updated_at = ? WHERE id = ?",
		(*fields.values(), schedule.revision + 1, time.time(), schedule.id),
	)
	changes.record(conn, "schedule", schedule.id, schedule.revision + 1)
