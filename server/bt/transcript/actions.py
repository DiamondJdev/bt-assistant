"""Pitches and their actions: proposing them, the owner's decisions, and every change of state.

A proposal is only ever decided by naming the revision the owner saw. bt/action_runner.py runs what was approved.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from bt.transcript import changes, inbox
from bt.transcript.direct import DirectError, new_id
from bt.transcript.pitches import row
from bt.transcript.store import REQUEST_SETTLED, TranscriptStore

Verdict = Literal["approve", "decline"]

# The states an action can move to. Those without a next one are final.
NEXT: dict[str, tuple[str, ...]] = {
	"proposed": ("approved", "declined", "superseded"),
	"approved": ("running", "superseded", "cancelled"),
	"running": ("succeeded", "failed", "uncertain"),
	"uncertain": ("succeeded", "failed"),
	"failed": ("approved", "superseded"),
	"succeeded": (), "declined": (), "superseded": (), "cancelled": (),
}
DECIDED: dict[str, str] = {"approve": "approved", "decline": "declined"}
CHANGED = "What this was based on has changed, so BT asks again."


class StaleActions(DirectError):
	def __init__(self, rows: Sequence[dict[str, Any]]) -> None:
		names = ", ".join(each["summary"] for each in rows)
		super().__init__("conflict", f"Nothing was decided, because this changed since you saw it: {names}.")
		self.stale = [{"action_id": each["id"], "revision": each["revision"]} for each in rows]


@dataclass(frozen=True)
class Proposal:
	kind: str
	arguments: dict[str, Any]
	summary: str
	group: str = ""
	source_revision: str | None = None
	id: str = field(default_factory=new_id)


@dataclass(frozen=True)
class Action:
	id: str
	pitch_id: str
	kind: str
	arguments: dict[str, Any]
	summary: str
	source_revision: str | None
	state: str
	outcome: str | None
	revision: int
	created_at: float
	job_id: str | None = None


def encoded(arguments: dict[str, Any]) -> str:
	return json.dumps(arguments, sort_keys=True)


_COLUMNS = "id, pitch_id, kind, arguments, summary, source_revision, state, outcome, revision, created_at, job_id"


def _action(values: Sequence[Any]) -> Action:
	action = Action(*values)
	return replace(action, arguments=json.loads(values[3]))


# -- proposing --


def propose(store: TranscriptStore, provider: str, title: str, text: str, proposals: Sequence[Proposal]) -> str:
	"""Opens a conversation with BT's proposal and returns its id, which is also the pitch's."""
	with store.transaction() as conn:
		return insert_pitch(conn, provider, title, text, proposals, time.time())


def propose_call(store: TranscriptStore, provider: str, call: Proposal) -> None:
	"""An outside agent's call, as a pitch of one action."""
	with store.transaction() as conn:
		_insert_call(conn, provider, call, time.time())


def adopt_queued(store: TranscriptStore, source_of: Callable[[str, dict[str, Any]], str | None]) -> None:
	"""Calls an older server queued as requests become pitches, and keep their ids so open clients can still answer.

	That server didn't save what a call was based on, so only changes from now on are noticed.
	"""
	with store.transaction() as conn:
		queued = conn.execute(
			"""SELECT id, provider, kind, summary, arguments, created_at FROM requests
				WHERE status = 'pending' AND arguments IS NOT NULL ORDER BY created_at, rowid"""
		).fetchall()
		for request_id, provider, kind, summary, arguments, made in queued:
			args = json.loads(arguments)
			call = Proposal(kind, args, summary, source_revision=source_of(kind, args), id=request_id)
			_insert_call(conn, provider, call, made)
			conn.execute("UPDATE requests SET status = 'moved' WHERE id = ?", (request_id,))
			changes.record(conn, "request", request_id, REQUEST_SETTLED)


def _insert_call(conn: sqlite3.Connection, provider: str, call: Proposal, now: float) -> None:
	title = f"An agent asks to run {call.kind}"
	# The text is all a model sees of the call when the owner asks about it.
	insert_pitch(conn, provider, title, f"{title}: {call.summary}", [call], now)


def insert_pitch(
	conn: sqlite3.Connection, provider: str, title: str, text: str, proposals: Sequence[Proposal], now: float,
	job_id: str | None = None,
) -> str:
	if not proposals:
		raise ValueError("a pitch needs an action")
	pitch_id = new_id()
	conn.execute("INSERT INTO sessions (id, started_at, label) VALUES (?, ?, ?)", (pitch_id, now, title))
	conn.execute("INSERT INTO turns (id, session_id, ts, role, text) VALUES (?, ?, ?, 'bt', ?)", (new_id(), pitch_id, now, text))
	changes.record(conn, "branch", changes.branch_key(pitch_id), 1)
	turn_id = None if inbox.is_inbox_job(conn, job_id) else inbox.post(conn, text, ts=now)
	conn.execute(
		"INSERT INTO pitches (id, revision, provider, title, created_at, turn_id) VALUES (?, 1, ?, ?, ?, ?)",
		(pitch_id, provider, title, now, turn_id),
	)
	changes.record(conn, "pitch", pitch_id, 1)
	for position, proposal in enumerate(proposals):
		insert_action(conn, pitch_id, position, proposal, now, job_id)
	return pitch_id


def insert_action(
	conn: sqlite3.Connection, pitch_id: str, position: int, proposal: Proposal, now: float, job_id: str | None = None
) -> None:
	conn.execute(
		"""INSERT INTO actions (id, pitch_id, group_name, position, kind, arguments, summary, source_revision,
			state, revision, created_at, updated_at, job_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'proposed', 1, ?, ?, ?)""",
		(
			proposal.id, pitch_id, proposal.group, position, proposal.kind, encoded(proposal.arguments),
			proposal.summary, proposal.source_revision, now, now, job_id,
		),
	)
	changes.record(conn, "action", proposal.id, 1)


# -- reading --


def get(store: TranscriptStore, action_id: str) -> Action | None:
	with store.transaction() as conn:
		found = conn.execute(f"SELECT {_COLUMNS} FROM actions WHERE id = ?", (action_id,)).fetchone()
	return _action(found) if found else None


def in_state(store: TranscriptStore, state: str) -> list[Action]:
	"""In the order they reached it."""
	with store.transaction() as conn:
		found = conn.execute(f"SELECT {_COLUMNS} FROM actions WHERE state = ? ORDER BY updated_at, rowid", (state,)).fetchall()
	return [_action(each) for each in found]


def waiting_calls(store: TranscriptStore) -> list[tuple[Action, str]]:
	"""Outside agents' calls that wait for the owner, each with who asks."""
	with store.transaction() as conn:
		columns = ", ".join(f"a.{name}" for name in _COLUMNS.split(", "))
		found = conn.execute(
			f"""SELECT {columns}, p.provider FROM actions a JOIN pitches p ON p.id = a.pitch_id
				WHERE a.state = 'proposed' AND p.provider != 'bt' ORDER BY a.created_at, a.rowid"""
		).fetchall()
	return [(_action(each[:-1]), each[-1]) for each in found]


# -- changing --


def move(conn: sqlite3.Connection, action_id: str, state: str, outcome: str | None = None) -> dict[str, Any]:
	"""Call inside a transaction. A move that NEXT doesn't allow raises and changes nothing."""
	current = _find(conn, action_id)
	if state not in NEXT[current["state"]]:
		raise ValueError(f"an action can't go from {current['state']} to {state}")
	revision = current["revision"] + 1
	conn.execute(
		"UPDATE actions SET state = ?, outcome = ?, revision = ?, updated_at = ? WHERE id = ?",
		(state, outcome, revision, time.time(), action_id),
	)
	changes.record(conn, "action", action_id, revision)
	return {"action_id": action_id, "revision": revision, "state": state}


def decide(conn: sqlite3.Connection, verdict: Verdict, pairs: Sequence[tuple[str, int]]) -> dict[str, Any]:
	"""The owner's decision on exactly these revisions: all of them, or a refusal that names the stale ones."""
	rows = [(_find(conn, action_id), revision) for action_id, revision in pairs]
	state = DECIDED[verdict]
	stale = [each for each, revision in rows if each["revision"] != revision or state not in NEXT[each["state"]]]
	if stale:
		raise StaleActions(stale)
	return {"actions": [move(conn, action_id, state) for action_id, _ in pairs]}


def _asked_by(conn: sqlite3.Connection, turn_id: str | None) -> int:
	"""How many questions an Inbox message has. An answer to the only one needn't say which it means."""
	return conn.execute(
		"SELECT COUNT(*) FROM actions a JOIN pitches p ON p.id = a.pitch_id WHERE p.turn_id = ? AND a.state != 'superseded'", (turn_id,)
	).fetchone()[0]


def press(conn: sqlite3.Connection, verdict: Verdict, pairs: Sequence[tuple[str, int]]) -> dict[str, Any]:
	"""A decision made with a button, which Inbox keeps as the owner's answer to the message that asked."""
	done = decide(conn, verdict, pairs)
	pressed, word = {action_id for action_id, _ in pairs}, {"approve": "Yes", "decline": "No"}[verdict]
	for pitch_id, turn_id in conn.execute(
		f"""SELECT id, turn_id FROM pitches WHERE id IN (SELECT pitch_id FROM actions WHERE id IN ({", ".join("?" * len(pressed))}))
			ORDER BY created_at, rowid""", tuple(pressed),
	).fetchall():
		asked = conn.execute("SELECT id, summary FROM actions WHERE pitch_id = ? ORDER BY position, rowid", (pitch_id,)).fetchall()
		chosen = [summary for action_id, summary in asked if action_id in pressed]
		text = word if len(chosen) == _asked_by(conn, turn_id) else f"{word} to: {', '.join(chosen)}"
		inbox.post(conn, text, role="user", input_mode="button", quoted_turn_id=turn_id)
	return done


_REPORTS = {
	"succeeded": "Done", "failed": "That didn't work", "cancelled": "Not done", "superseded": "Not done yet",
	"uncertain": "I can't tell whether this happened",
}


def report(conn: sqlite3.Connection, pitch_id: str) -> None:
	"""Once nothing in a pitch is still going, says in Inbox what became of everything BT finished since the last time."""
	if conn.execute("SELECT 1 FROM actions WHERE pitch_id = ? AND state IN ('approved', 'running')", (pitch_id,)).fetchone():
		return
	# A draft that a newer one replaced was never approved, so that isn't an outcome.
	settled = conn.execute(
		"""SELECT a.state, a.summary, a.outcome, a.updated_at, p.turn_id FROM actions a JOIN pitches p ON p.id = a.pitch_id
			WHERE p.id = ? AND a.updated_at > COALESCE(p.reported, 0)
			AND (a.state IN ('succeeded', 'failed', 'cancelled', 'uncertain') OR (a.state = 'superseded' AND a.outcome = ?))
			ORDER BY a.position, a.rowid""", (pitch_id, CHANGED),
	).fetchall()
	if not settled:
		return
	turn_id = settled[0][4]
	named = _asked_by(conn, turn_id) != 1

	def line(state: str, summary: str, outcome: str | None) -> str:
		about = f": {summary.rstrip('.')}" if named else ""
		return f"{_REPORTS[state]}{about}. {outcome or ''}".rstrip()

	inbox.post(conn, "\n".join(line(*each[:3]) for each in settled), quoted_turn_id=turn_id)
	conn.execute("UPDATE pitches SET reported = ? WHERE id = ?", (max(each[3] for each in settled), pitch_id))


def supersede(store: TranscriptStore, action: Action, source_revision: str) -> None:
	"""The source changed after the owner approved: the same proposal again, based on what is there now."""
	with store.transaction() as conn:
		move(conn, action.id, "superseded", CHANGED)
		old = _find(conn, action.id)
		again = Proposal(action.kind, action.arguments, action.summary, old["group_name"], source_revision)
		insert_action(conn, action.pitch_id, old["position"], again, time.time(), action.job_id)
		conn.execute(
			"INSERT INTO action_links (session_id, action_id, branch_id) SELECT session_id, ?, branch_id FROM action_links WHERE action_id = ?",
			(again.id, action.id),
		)
		report(conn, action.pitch_id)


def _find(conn: sqlite3.Connection, action_id: str) -> dict[str, Any]:
	found = row(conn, "SELECT id, summary, state, revision, group_name, position FROM actions WHERE id = ?", action_id)
	if found is None:
		raise DirectError("not_found", "BT doesn't have that action.")
	return found
