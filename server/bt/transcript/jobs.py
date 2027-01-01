"""Jobs: what the owner delegated, and replies in Inbox. What each may do next, and everything written about one.

bt/job_runner.py runs them. Every function that takes a connection belongs inside a transaction.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from bt.config import get_config
from bt.llm.handoff import HANDOFF_BYTES
from bt.tools.registry import ToolFailure
from bt.transcript import actions, branches, changes, inbox, pitches
from bt.transcript.branches import PATH
from bt.transcript.direct import DirectError, new_id, not_inbox
from bt.transcript.inbox import INBOX
from bt.transcript.pitches import row
from bt.transcript.store import TranscriptStore, Turn


@dataclass(frozen=True)
class Kind:
	waits_for_approval: bool  # if not, it ends with its answer, and what it asked for goes on without it
	lane: str  # jobs in one lane run one at a time
	history_bytes: int


KINDS: dict[str, Kind] = {
	"delegated": Kind(True, "jobs", HANDOFF_BYTES),
	"reply": Kind(False, "inbox", 8_000),  # to the owner, in Inbox
}

# The states a job can move to. Those without a next one are final.
NEXT: dict[str, tuple[str, ...]] = {
	"queued": ("running", "paused", "failed", "cancelled"),
	"running": ("settling", "paused", "needs_review", "failed", "cancelled"),
	"paused": ("running", "settling", "needs_review", "failed", "cancelled"),
	"settling": ("running", "paused", "needs_review", "completed", "failed", "cancelled"),
	"needs_review": ("running", "settling", "paused", "failed", "cancelled"),
	"completed": (), "failed": (), "cancelled": (),
}
OPEN = tuple(state for state, after in NEXT.items() if after)
APPROVAL = "Waiting for your approval in Inbox."
UNCERTAIN = "BT can't tell whether one of this job's changes happened. Check it, then cancel the job."
CANCELLED = "You cancelled its job."
DECIDE_TOOL = "decide_request"
NOT_STARTED = -1  # no attempt has finished with the actions there are now
# An action in one of these answers a repeat of the same call.
_ASKED = ("proposed", "approved", "running", "uncertain", "succeeded", "declined")


@dataclass(frozen=True)
class Job:
	id: str
	kind: str
	session_id: str
	branch_id: str
	turn_id: str
	instruction: str
	provider: str
	mac_profile: str | None
	state: str
	reason: str | None
	outcome: str | None
	answer: str | None
	seen_actions: int
	cancel_requested: int
	result_turn_id: str | None
	decides_upto: float | None
	revision: int


_COLUMNS = ", ".join(Job.__dataclass_fields__)


def find(conn: sqlite3.Connection, job_id: str) -> Job:
	found = row(conn, f"SELECT {_COLUMNS} FROM jobs WHERE id = ?", job_id)
	if found is None:
		raise DirectError("not_found", "BT doesn't have that job.")
	return Job(**found)


def open_ids(store: TranscriptStore) -> list[str]:
	"""Jobs with something left to do, oldest first. A finished one still has to add its result."""
	with store.transaction() as conn:
		return [each[0] for each in conn.execute(
			f"""SELECT id FROM jobs WHERE state IN ({', '.join('?' * len(OPEN))}) OR result_turn_id IS NULL
				ORDER BY created_at, rowid""", OPEN,
		)]


# -- the owner's commands --


def delegate(
	conn: sqlite3.Connection, session_id: str, branch_id: str, turn_id: str, instruction: str, provider: str,
	mac_profile: str | None,
) -> dict[str, Any]:
	not_inbox(session_id)
	if (session_id, branch_id, turn_id) == ("", branches.MAIN_BRANCH, ""):
		session_id, turn_id = _open_conversation(conn, instruction, provider)
	if branches.position(conn, session_id, branch_id, turn_id) is None:
		raise DirectError("not_found", "That message isn't in this conversation.")
	job_id = _insert(conn, "delegated", session_id, branch_id, turn_id, instruction, provider, mac_profile)
	return {"job_id": job_id, "revision": 1, "session_id": session_id}


def send(conn: sqlite3.Connection, text: str, quoted_turn_id: str | None, seen_turn_id: str | None) -> dict[str, Any]:
	"""The owner's message in Inbox, and the reply to it. Only requests up to the last message they had seen can be decided by it."""
	seen = inbox.sent_at(conn, seen_turn_id) if seen_turn_id else 0.0
	if seen is None or (quoted_turn_id and inbox.sent_at(conn, quoted_turn_id) is None):
		raise DirectError("not_found", "That message isn't in Inbox.")
	turn_id = inbox.post(conn, text, role="user", input_mode="text", quoted_turn_id=quoted_turn_id)
	job = _not_started(conn)
	if job:
		_write(
			conn, job, turn_id=turn_id, instruction=f"{job.instruction}\n\n{text}", decides_upto=min(job.decides_upto or 0.0, seen),
		)
	job_id = job.id if job else _insert(conn, "reply", INBOX, branches.MAIN_BRANCH, turn_id, text, get_config().provider, None, seen)
	return {"turn_id": turn_id, "job_id": job_id, "revision": branches.revision(conn, INBOX, branches.MAIN_BRANCH)}


def _not_started(conn: sqlite3.Connection) -> Job | None:
	"""The newest reply, if another message can still join it. One that decided something answers only what it has."""
	newest = conn.execute("SELECT id FROM jobs WHERE kind = 'reply' ORDER BY created_at DESC, rowid DESC LIMIT 1").fetchone()
	job = find(conn, newest[0]) if newest else None
	waiting = job and (job.state == "queued" or (job.state == "paused" and job.seen_actions == NOT_STARTED))
	return job if waiting and not job.cancel_requested and not decided(conn, job.id) else None


def _insert(
	conn: sqlite3.Connection, kind: str, session_id: str, branch_id: str, turn_id: str, instruction: str, provider: str,
	mac_profile: str | None = None, decides_upto: float | None = None,
) -> str:
	job_id, now = new_id(), time.time()
	conn.execute(
		"""INSERT INTO jobs (id, kind, session_id, branch_id, turn_id, instruction, provider, mac_profile, decides_upto,
			state, seen_actions, revision, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, 1, ?, ?)""",
		(job_id, kind, session_id, branch_id, turn_id, instruction, provider, mac_profile, decides_upto, NOT_STARTED, now, now),
	)
	changes.record(conn, "job", job_id, 1)
	return job_id


def _open_conversation(conn: sqlite3.Connection, instruction: str, provider: str) -> tuple[str, str]:
	session_id, turn_id, now = new_id(), new_id(), time.time()
	conn.execute("INSERT INTO sessions (id, started_at, provider) VALUES (?, ?, ?)", (session_id, now, provider))
	conn.execute(
		"INSERT INTO turns (id, session_id, ts, role, text, input_mode) VALUES (?, ?, ?, 'user', ?, 'text')",
		(turn_id, session_id, now, instruction),
	)
	changes.record(conn, "branch", changes.branch_key(session_id), 1)
	return session_id, turn_id


def cancel(conn: sqlite3.Connection, job_id: str, revision: int) -> dict[str, Any]:
	job = find(conn, job_id)
	if not NEXT[job.state]:
		raise DirectError("invalid", "That job is already over.", job.revision)
	if job.revision != revision:
		raise DirectError("conflict", "That job has changed since you saw it.", job.revision)
	# Nothing it asked for may start after this commit.
	for action_id, state in _own(conn, job_id):
		if state == "proposed":
			actions.move(conn, action_id, "declined", CANCELLED)
		elif state == "approved":
			actions.move(conn, action_id, "cancelled", CANCELLED)
			actions.report(conn, conn.execute("SELECT pitch_id FROM actions WHERE id = ?", (action_id,)).fetchone()[0])
	left = {state for _, state in _own(conn, job_id)}
	# The runner ends what is still going. From needs_review, the owner already knows what BT can't tell.
	busy = job.state == "running" or "running" in left or ("uncertain" in left and job.state != "needs_review")
	if busy:
		_write(conn, job, cancel_requested=1)
	else:
		move(conn, job, "cancelled")
	now = find(conn, job_id)
	return {"job_id": job_id, "revision": now.revision, "state": now.state}


# -- moving on --


def move(conn: sqlite3.Connection, job: Job, state: str, reason: str | None = None, **fields: Any) -> None:
	"""A move that NEXT doesn't allow raises and changes nothing. Saying the same thing again isn't news."""
	wanted = {"state": state, "reason": reason, **fields}
	if all(getattr(job, name) == value for name, value in wanted.items()):
		return
	if state != job.state and state not in NEXT[job.state]:
		raise ValueError(f"a job can't go from {job.state} to {state}")
	_write(conn, job, **wanted)


def advance(conn: sqlite3.Connection, job_id: str) -> Literal["run", "deliver", "wait"]:
	"""Settles what the job's actions and answer already decide, and says what is left for the runner."""
	job = find(conn, job_id)
	if not NEXT[job.state]:
		return "wait" if job.result_turn_id else "deliver"
	if not KINDS[job.kind].waits_for_approval:
		return _advance_answer(conn, job)
	states = {state for _, state in _own(conn, job_id)}
	if states & {"approved", "running"}:
		if not job.cancel_requested:
			move(conn, job, "settling")
		return "wait"
	if "uncertain" in states:
		move(conn, job, "needs_review", UNCERTAIN)
		return "wait"
	if job.cancel_requested:
		move(conn, job, "cancelled")
		return "deliver"
	if "proposed" in states:
		move(conn, job, "paused", APPROVAL)
		return "wait"
	if actions_seen(conn, job_id) == job.seen_actions:
		move(conn, job, "completed", outcome=job.answer)
		return "deliver"
	return "run"


def _advance_answer(conn: sqlite3.Connection, job: Job) -> Literal["run", "deliver", "wait"]:
	"""One that waits for nothing it asked for. The oldest goes first, so answers come in the order of the messages."""
	if job.cancel_requested:
		move(conn, job, "cancelled")
		return "deliver"
	if job.answer is not None:
		move(conn, job, "completed", outcome=job.answer)
		return "deliver"
	behind = conn.execute(
		f"""SELECT 1 FROM jobs WHERE kind = ? AND state IN ({', '.join('?' * len(OPEN))})
			AND (created_at, rowid) < (SELECT created_at, rowid FROM jobs WHERE id = ?)""", (job.kind, *OPEN, job.id),
	).fetchone()
	return "wait" if behind else "run"


def actions_seen(conn: sqlite3.Connection, job_id: str) -> int:
	"""Grows whenever the job asks for something or one of its actions changes, a failed one approved again included."""
	return conn.execute("SELECT COALESCE(SUM(revision), 0) FROM actions WHERE job_id = ?", (job_id,)).fetchone()[0]


def uncertain(store: TranscriptStore, job_id: str) -> bool:
	with store.transaction() as conn:
		return any(state == "uncertain" for _, state in _own(conn, job_id))


def deliver(store: TranscriptStore, job_id: str) -> None:
	"""Adds the result to the conversation once. While a turn is open there, it waits."""
	with store.transaction() as conn:
		job = find(conn, job_id)
		if job.result_turn_id or NEXT[job.state] or store.is_busy(job.session_id):
			return
		compute, steps = job.provider if job.state == "completed" else None, _steps(conn, job_id)
		if job.session_id == INBOX:
			turn_id = inbox.post(conn, _result(job), compute=compute, steps=steps)
			inbox.carry_all(conn, job_id, turn_id)
		else:
			turn_id = new_id()
			store.insert_turn(Turn(
				turn_id, job.session_id, time.time(), "bt", _result(job), branch_id=job.branch_id, compute=compute, steps=steps,
			))
		_write(conn, job, result_turn_id=turn_id)


def _result(job: Job) -> str:
	if not KINDS[job.kind].waits_for_approval:
		return {"completed": job.outcome, "failed": f"I couldn't answer that. {job.outcome}"}.get(job.state, "Stopped.")
	asked = " ".join(job.instruction.split())
	asked = asked if len(asked) <= 80 else asked[:80] + "…"
	if job.state == "completed":
		return f"Finished on Firefly: “{asked}”\n\n{job.outcome}"
	if job.state == "failed":
		return f"Failed on Firefly: “{asked}”\n\n{job.outcome}"
	return f"Cancelled on Firefly: “{asked}”"


# -- what a running job does and knows --


def propose(store: TranscriptStore, job_id: str, call: actions.Proposal) -> str:
	"""Asks the owner for one change. Returns what to tell the model."""
	with store.transaction() as conn:
		job = find(conn, job_id)
		if job.state != "running" or job.cancel_requested:
			return "This job was stopped, so nothing was asked for."
		for state, outcome in conn.execute(
			"SELECT state, outcome FROM actions WHERE job_id = ? AND kind = ? AND arguments = ? ORDER BY created_at DESC, rowid DESC",
			(job_id, call.kind, actions.encoded(call.arguments)),
		):
			if state in _ASKED:
				return f"You already asked for this. It is {state}{f': {outcome}' if outcome else ''}."
		title = f"A Firefly job asks to run {call.kind}"
		actions.insert_pitch(conn, "job", title, f"{title}: {call.summary}", [call], time.time(), job_id)
		_step(conn, job, call.kind, call.id)
	if KINDS[job.kind].waits_for_approval:
		return "Pilot has to approve this first. Finish what you can without it. BT starts you again with the outcome."
	return "Pilot is asked under your message, with Yes and No. It isn't done yet, and BT reports what comes of it by itself."


def decide(
	store: TranscriptStore, job_id: str, request: str, verdict: actions.Verdict, takes_typed_yes: Callable[[str, str | None], bool],
) -> str:
	"""The owner's typed answer to one open request, as a reply understood it. Returns what to tell the model.

	The step it leaves says that this reply has decided, in the same commit, so an attempt after a crash can't do it again.
	"""
	with store.transaction() as conn:
		job = find(conn, job_id)
		if job.state != "running" or job.cancel_requested:
			return ToolFailure("This reply was stopped, so nothing was decided.")
		found = [each for each in inbox.open_requests(conn) if each["ref"] == request.strip("[] \n")]
		if len(found) != 1:
			refusal = "That isn't an open request."
		elif found[0]["asked_at"] > (job.decides_upto or 0):
			refusal = "Pilot hadn't seen that request when they wrote this, so this message can't decide it. Ask them about it."
		elif verdict == "approve" and not takes_typed_yes(found[0]["kind"], found[0]["job_id"]):
			refusal = "Typing isn't enough to approve this one. Ask Pilot to press Yes on the request."
		else:
			refusal = None
		if refusal:
			_step(conn, job, DECIDE_TOOL, worked=False)
			return ToolFailure(refusal)
		[asked] = found
		actions.decide(conn, verdict, [(asked["id"], asked["revision"])])
		_step(conn, job, DECIDE_TOOL, worked=True, decided=f"{'yes' if verdict == 'approve' else 'no'} to “{asked['summary']}”")
	if verdict == "decline":
		return f"Declined: {asked['summary']}"
	return f"Approved: {asked['summary']}\nBT does it now, and Pilot sees what came of it before your reply. Don't say it's done, under way or still to come."


def decided(conn: sqlite3.Connection, job_id: str) -> tuple[str, ...]:
	"""What a reply has decided, in words."""
	return tuple(row[0] for row in conn.execute(
		"""SELECT json_extract(s.value, '$.decided') FROM jobs j, json_each(j.step_log) s
			WHERE j.id = ? AND json_extract(s.value, '$.decided') IS NOT NULL""", (job_id,),
	))


def answering(conn: sqlite3.Connection, job: Job) -> tuple[int, int]:
	"""The positions of the messages a reply answers: after the first, up to the second. Others may have come in between."""
	earlier = conn.execute(
		"""SELECT turn_id FROM jobs WHERE kind = 'reply' AND (created_at, rowid) < (SELECT created_at, rowid FROM jobs WHERE id = ?)
			ORDER BY created_at DESC, rowid DESC LIMIT 1""", (job.id,),
	).fetchone()
	after = branches.position(conn, job.session_id, job.branch_id, earlier[0]) if earlier else 0
	return after or 0, branches.position(conn, job.session_id, job.branch_id, job.turn_id) or 0


def used(store: TranscriptStore, job_id: str, tool: str) -> int:
	"""Notes a tool before it runs. Returns the step's place, for ended()."""
	with store.transaction() as conn:
		return _step(conn, find(conn, job_id), tool)


# Apps see this only with the result, so the job itself hasn't changed for them.
def ended(store: TranscriptStore, job_id: str, step: int, worked: bool) -> None:
	with store.transaction() as conn:
		conn.execute(
			"UPDATE jobs SET step_log = json_set(step_log, ?, json(?)) WHERE id = ?",
			(f"$[{step}].worked", json.dumps(worked), job_id),
		)


def known_actions(conn: sqlite3.Connection, job: Job) -> list[dict[str, Any]]:
	"""Its own actions, and those from the part of the conversation it can read."""
	at = branches.position(conn, job.session_id, job.branch_id, job.turn_id)
	until = dict(conn.execute(
		f"{PATH} SELECT branch_id, MAX(ts) FROM path WHERE at <= :at GROUP BY branch_id",
		{"session": job.session_id, "branch": job.branch_id, "at": at},
	).fetchall())

	def readable(action: dict[str, Any]) -> bool:
		return action["asked_by"] == job.id or action["asked_at"] <= until.get(action["branch_id"], 0)

	return pitches.linked(conn, job.session_id, readable)


def _own(conn: sqlite3.Connection, job_id: str) -> Sequence[tuple[str, str]]:
	return conn.execute("SELECT id, state FROM actions WHERE job_id = ?", (job_id,)).fetchall()


def _step(conn: sqlite3.Connection, job: Job, tool: str, action_id: str | None = None, **more: Any) -> int:
	[at] = conn.execute(
		"""UPDATE jobs SET steps = steps + 1, last_tool = ?, step_log = json_insert(step_log, '$[#]', json(?)) WHERE id = ?
			RETURNING json_array_length(step_log) - 1""",
		(tool, json.dumps({"name": tool, "worked": None, "action": action_id, **more}), job.id),
	).fetchone()
	_write(conn, job)
	return at


def _steps(conn: sqlite3.Connection, job_id: str) -> tuple[dict[str, Any], ...]:
	"""What a job that is over did, as stored with its result. A change is listed by what became of it: asking isn't doing."""
	# One that was asked again because its source changed goes by the newest, which took its place in the pitch.
	became = dict(conn.execute(
		"""SELECT id, (SELECT state FROM actions b WHERE (b.pitch_id, b.position) = (a.pitch_id, a.position)
			ORDER BY created_at DESC, rowid DESC LIMIT 1) FROM actions a WHERE job_id = ?""", (job_id,),
	).fetchall())

	def shown(name: str, worked: bool | None, action: str | None, decided: str | None = None) -> dict[str, Any] | None:
		match became.get(action, "uncertain") if action else None:
			case None:
				return {"kind": "tool", "name": name, "worked": worked}
			case "proposed":  # only in Inbox, where the message itself has the question
				return None
			case "declined":
				return {"kind": "refused", "name": name, "worked": None}
			case "succeeded" | "failed" | "cancelled" as state:
				return {"kind": "tool", "name": name, "worked": state == "succeeded"}
			case _:  # nobody can tell, its record is gone, or the owner approved a failed one again and it isn't done
				return {"kind": "unconfirmed", "name": name, "worked": None}

	[log] = conn.execute("SELECT step_log FROM jobs WHERE id = ?", (job_id,)).fetchone()
	return tuple(step for each in json.loads(log) if (step := shown(**each)))


def _write(conn: sqlite3.Connection, job: Job, **fields: Any) -> None:
	columns = "".join(f"{name} = ?, " for name in fields)
	conn.execute(
		f"UPDATE jobs SET {columns}revision = ?, updated_at = ? WHERE id = ?",
		(*fields.values(), job.revision + 1, time.time(), job.id),
	)
	changes.record(conn, "job", job.id, job.revision + 1)
