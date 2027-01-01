"""Turns the Mac app runs itself. Firefly reserves each one, then stores its reply exactly once.

A branch's revision is the number of turns on its path, so every other writer advances it too.
"""

from __future__ import annotations

import sqlite3
import time
import uuid
from dataclasses import dataclass
from typing import Any, Literal

from bt.config import PROVIDERS
from bt.transcript import attachments, branches, pitches
from bt.transcript.branches import MAIN_BRANCH, PATH
from bt.transcript.inbox import INBOX
from bt.transcript.store import TranscriptStore, Turn

HISTORY_TURNS = 50
HISTORY_BYTES = 64_000
RESULTS = ("completed", "failed", "interrupted")

Code = Literal["busy", "conflict", "not_found", "invalid", "attachment_missing", "failed"]


class DirectError(Exception):
	def __init__(self, code: Code, message: str, revision: int | None = None) -> None:
		super().__init__(message)
		self.code = code
		self.revision = revision  # the branch's current one, when it helps the app catch up


@dataclass(frozen=True)
class Fork:
	"""Sends a message as a new branch, in place of the one after `turn_id`. None replaces the first."""
	turn_id: str | None


@dataclass(frozen=True)
class Ticket:
	request_id: str
	turn_id: str
	session_id: str
	branch_id: str
	revision: int
	provider: str
	profile_id: str
	state: str
	history: tuple[dict[str, Any], ...]  # ends with the new message; older turns are dropped to fit
	resume_ref: str | None  # this profile's own provider session
	seen_revision: int  # how many turns that session has already seen
	actions: tuple[dict[str, Any], ...]  # everything done or asked for from this conversation, on any branch


@dataclass(frozen=True)
class Receipt:
	turn_id: str
	session_id: str
	branch_id: str
	status: str
	revision: int
	reply_id: str | None


@dataclass(frozen=True)
class Status:
	session_id: str
	branch_id: str
	revision: int
	ticket: Ticket | None
	receipt: Receipt | None
	actions: tuple[dict[str, Any], ...]  # so the app can tell whether a message fits before it sends one
	resume_refs: dict[str, str]  # this profile's own session on the branch, by provider


def not_inbox(session_id: str) -> None:
	"""Raises for the one conversation that isn't a chat."""
	if session_id == INBOX:
		raise DirectError("invalid", "Inbox isn't a chat. It can't be renamed, copied or deleted, and BT answers there by itself.")


def new_id() -> str:
	return str(uuid.uuid4())


class DirectTurns:
	def __init__(self, store: TranscriptStore) -> None:
		self._store = store

	def begin(
		self, session_id: str, request_id: str, revision: int, provider: str, text: str, profile_id: str,
		branch_id: str = MAIN_BRANCH, fork: Fork | None = None, attachment_ids: tuple[str, ...] = (),
	) -> Ticket:
		"""Store the owner's message and reserve its reply. `branch_id` is where it goes, or what it forks from."""
		not_inbox(session_id)
		with self._store.transaction() as conn:
			current = _revision(conn, session_id, branch_id) if session_id else 0
			if fork:
				_check_fork(conn, session_id, branch_id, fork, revision, current)
			known = _find(conn, "d.profile_id = ? AND d.request_id = ?", profile_id, request_id)
			if known:
				# With the revision, the branch asked for also says which turn a fork came after.
				same = tuple(known[key] for key in ("provider", "text", "requested_branch", "forked")) == (
					provider, text, branch_id, bool(fork)
				) and known["revision"] - 1 == revision and _attached(conn, known["turn_id"]) == attachment_ids
				if not same or session_id not in (known["requested_session"], known["session_id"]):
					raise DirectError("conflict", "That request was already used for another message.")
				return _ticket(conn, known)
			if session_id and self._store.is_busy(session_id):
				raise DirectError("busy", "Another reply is still open in this conversation.", current)
			if not fork and revision != current:
				raise DirectError("conflict", "The conversation has changed.", current)
			if not session_id and branch_id != MAIN_BRANCH:
				raise DirectError("not_found", "Branch not found.")
			target = session_id or new_id()
			if not session_id:
				conn.execute("INSERT INTO sessions (id, started_at) VALUES (?, ?)", (target, time.time()))
			conn.execute(
				"UPDATE sessions SET provider = ?, fallback_from = NULL WHERE id = ? AND provider IS NOT ?",
				(provider, target, provider),
			)
			branch = branch_id
			if fork:
				branch = new_id()
				branches.create(conn, target, branch, fork.turn_id)
			branches.activate(conn, target, branch)
			resume_ref, seen = _resume(conn, target, branch, profile_id, provider)
			turn = Turn(new_id(), target, time.time(), "user", text, input_mode="text", branch_id=branch)
			self._store.insert_turn(turn)
			if not attachments.claim(conn, profile_id, target, turn.id, attachment_ids):
				raise DirectError("attachment_missing", "A file on this message isn't on the server. Upload it again.")
			conn.execute(
				"""INSERT INTO direct_turns (turn_id, session_id, profile_id, request_id, requested_session,
					provider, revision, resume_ref, seen_revision, state, branch_id, requested_branch, forked)
					VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'running', ?, ?, ?)""",
				(turn.id, target, profile_id, request_id, session_id, provider, revision + 1, resume_ref, seen,
					branch, branch_id, bool(fork)),
			)
			return _ticket(conn, _get(conn, turn.id))

	def finish(
		self, turn_id: str, revision: int, status: str, text: str, native_ref: str | None, steps: tuple[dict[str, Any], ...] = (),
	) -> Receipt:
		"""Store how a turn ended, once. `steps` describe a completed reply; a repeat may differ in them, and the first stay."""
		if status not in RESULTS or (status == "completed" and not text.strip()):
			raise DirectError("invalid", "A finished turn needs a known status and a reply.")
		with self._store.transaction() as conn:
			row = _get(conn, turn_id)
			if row["revision"] != revision:
				raise DirectError("conflict", "That revision isn't this turn's.")
			if row["state"] != "running":
				said = row["reply"] if row["state"] == "completed" else row["partial"]
				if (row["state"], said, row["native_ref"]) != (status, text, native_ref):
					raise DirectError("conflict", f"This turn already ended as {row['state']}.")
				return _receipt(row)
			reply_id = None
			if status == "completed":
				reply_id = new_id()
				self._store.insert_turn(
					Turn(
						reply_id, row["session_id"], time.time(), "bt", text,
						compute=row["provider"], branch_id=row["branch_id"], steps=steps,
					)
				)
			receipt = _close(conn, row, status, reply_id, None if reply_id else text, native_ref)
		self._store.wake()  # a job's result may be waiting for this turn to end
		return receipt

	def cancel(self, turn_id: str) -> Receipt:
		"""End an open turn without a reply. A turn that already ended keeps its receipt."""
		with self._store.transaction() as conn:
			row = _get(conn, turn_id)
			receipt = _close(conn, row, "cancelled") if row["state"] == "running" else _receipt(row)
		self._store.wake()
		return receipt

	def status(
		self, profile_id: str, *, request_id: str | None = None, session_id: str | None = None, branch_id: str | None = None,
	) -> Status:
		"""One of this profile's requests, or a branch (the active one unless named) with this profile's open turn.

		The open turn may be on another branch: a conversation has at most one.
		"""
		with self._store.transaction() as conn:
			if request_id is not None:
				row = _find(conn, "d.profile_id = ? AND d.request_id = ?", profile_id, request_id)
				if row is None:
					raise DirectError("not_found", "No such turn.")
				target, branch = row["session_id"], row["branch_id"]
			else:
				row = _find(
					conn, "d.session_id = ? AND d.profile_id = ? AND d.state = 'running'", session_id, profile_id
				)
				target, branch = session_id, branch_id or branches.active(conn, session_id)
			ended = row and row["state"] != "running"
			return Status(
				target, branch, _revision(conn, target, branch), _ticket(conn, row) if row else None,
				_receipt(row) if ended else None, _actions(conn, target), _resume_refs(conn, target, branch, profile_id),
			)

	def open_branch(self, turn_id: str) -> tuple[str, str]:
		"""The conversation and branch a running turn may read."""
		with self._store.transaction() as conn:
			row = _get(conn, turn_id)
			if row["state"] != "running":
				raise DirectError("conflict", "That turn has ended.")
			return row["session_id"], row["branch_id"]

	def require_owner(self, turn_id: str, profile_id: str) -> None:
		with self._store.transaction() as conn:
			if _get(conn, turn_id)["profile_id"] != profile_id:
				raise DirectError("conflict", "Another app started this turn.")


# The turn with its message and reply texts, or None.
def _find(conn: sqlite3.Connection, where: str, *args: str | None) -> dict | None:
	cursor = conn.execute(
		f"""SELECT d.*, u.text AS text, r.text AS reply FROM direct_turns d
			JOIN turns u ON u.id = d.turn_id LEFT JOIN turns r ON r.id = d.reply_id WHERE {where}""", args,
	)
	row = cursor.fetchone()
	return dict(zip((column[0] for column in cursor.description), row)) if row else None


def _get(conn: sqlite3.Connection, turn_id: str) -> dict:
	row = _find(conn, "d.turn_id = ?", turn_id)
	if row is None:
		raise DirectError("not_found", "No such turn.")
	return row


def _revision(conn: sqlite3.Connection, session_id: str, branch_id: str) -> int:
	if not conn.execute("SELECT 1 FROM sessions WHERE id = ?", (session_id,)).fetchone():
		raise DirectError("not_found", "Conversation not found.")
	if not branches.exists(conn, session_id, branch_id):
		raise DirectError("not_found", "Branch not found.")
	return branches.revision(conn, session_id, branch_id)


def _check_fork(
	conn: sqlite3.Connection, session_id: str, branch_id: str, fork: Fork, revision: int, current: int
) -> None:
	at = branches.position(conn, session_id, branch_id, fork.turn_id) if fork.turn_id else 0
	if not session_id or at is None:
		raise DirectError("not_found", "That message isn't in this conversation.")
	if at != revision:
		raise DirectError("conflict", "That message is somewhere else in the conversation.", current)
	if at == current:
		raise DirectError("invalid", "There is no message there to replace.")


# Kept apart from provider_refs: Firefly must never resume a session that lives on the Mac.
# One from before the owner's last edit of a memory may hold the old words, so it isn't used again.
def _resume(
	conn: sqlite3.Connection, session_id: str, branch_id: str, profile_id: str, provider: str
) -> tuple[str | None, int]:
	row = conn.execute(
		"""SELECT d.native_ref, d.final_revision FROM direct_turns d JOIN turns u ON u.id = d.turn_id
			WHERE d.session_id = ? AND d.branch_id = ? AND d.profile_id = ? AND d.provider = ? AND d.native_ref IS NOT NULL
			AND u.ts > (SELECT COALESCE(MAX(created_at), 0) FROM command_receipts WHERE name IN ('correct_memory', 'delete_memory'))
			ORDER BY d.final_revision DESC, d.rowid DESC LIMIT 1""",
		(session_id, branch_id, profile_id, provider),
	).fetchone()
	return row or (None, 0)


def _resume_refs(conn: sqlite3.Connection, session_id: str, branch_id: str, profile_id: str) -> dict[str, str]:
	found = {provider: _resume(conn, session_id, branch_id, profile_id, provider)[0] for provider in PROVIDERS}
	return {provider: ref for provider, ref in found.items() if ref}


def _attached(conn: sqlite3.Connection, turn_id: str) -> tuple[str, ...]:
	return tuple(file["id"] for file in attachments.of_turns(conn, [turn_id]).get(turn_id, ()))


# Counted back from the reserved message, so a late repeat gets the same history.
def _history(conn: sqlite3.Connection, row: dict) -> tuple[dict[str, Any], ...]:
	kept: list[dict[str, Any]] = []
	budget = HISTORY_BYTES
	rows = conn.execute(
		f"{PATH} SELECT id, role, text FROM path WHERE at <= :at ORDER BY at DESC LIMIT :limit",
		{"session": row["session_id"], "branch": row["branch_id"], "at": row["revision"], "limit": HISTORY_TURNS},
	).fetchall()
	files = attachments.of_turns(conn, [row[0] for row in rows])
	for turn_id, role, text in rows:
		budget -= len(text.encode())
		if kept and budget < 0:
			break
		names = {"attachments": [file["name"] for file in files[turn_id]]} if turn_id in files else {}
		kept.append({"role": role, "text": text, **names})
	return tuple(reversed(kept))


def _actions(conn: sqlite3.Connection, session_id: str) -> tuple[dict[str, Any], ...]:
	return tuple(pitches.linked(conn, session_id))


def _ticket(conn: sqlite3.Connection, row: dict) -> Ticket:
	return Ticket(
		request_id=row["request_id"], turn_id=row["turn_id"], session_id=row["session_id"], branch_id=row["branch_id"],
		revision=row["revision"], provider=row["provider"], profile_id=row["profile_id"], state=row["state"],
		history=_history(conn, row), resume_ref=row["resume_ref"], seen_revision=row["seen_revision"],
		actions=_actions(conn, row["session_id"]),
	)


def _receipt(row: dict) -> Receipt:
	return Receipt(row["turn_id"], row["session_id"], row["branch_id"], row["state"], row["final_revision"], row["reply_id"])


def _close(
	conn: sqlite3.Connection, row: dict, state: str,
	reply_id: str | None = None, partial: str | None = None, native_ref: str | None = None,
) -> Receipt:
	conn.execute(
		"""UPDATE direct_turns SET state = ?, reply_id = ?, partial = ?, native_ref = ?, final_revision = ?
			WHERE turn_id = ?""",
		(state, reply_id, partial, native_ref, _revision(conn, row["session_id"], row["branch_id"]), row["turn_id"]),
	)
	return _receipt(_get(conn, row["turn_id"]))
