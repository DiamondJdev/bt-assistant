"""Turns the Mac app runs itself. Firefly reserves each one, then stores its reply exactly once.

A conversation's revision is its number of turns, so every other writer advances it too.
"""

from __future__ import annotations

import sqlite3
import time
import uuid
from dataclasses import dataclass
from typing import Literal

from bt.transcript.changes import MAIN_BRANCH
from bt.transcript.store import TranscriptStore, Turn

HISTORY_TURNS = 50
HISTORY_BYTES = 64_000
RESULTS = ("completed", "failed", "interrupted")

Code = Literal["busy", "conflict", "not_found", "invalid"]


class DirectError(Exception):
	def __init__(self, code: Code, message: str, revision: int | None = None) -> None:
		super().__init__(message)
		self.code = code
		self.revision = revision  # the conversation's current one, when it helps the app catch up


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
	history: tuple[dict[str, str], ...]  # ends with the new message; older turns are dropped to fit
	resume_ref: str | None  # this profile's own provider session
	seen_revision: int  # how many turns that session has already seen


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


def new_id() -> str:
	return str(uuid.uuid4())


class DirectTurns:
	def __init__(self, store: TranscriptStore) -> None:
		self._store = store

	def begin(
		self, session_id: str, request_id: str, revision: int, provider: str, text: str, profile_id: str,
		branch_id: str = MAIN_BRANCH,
	) -> Ticket:
		with self._store.transaction() as conn:
			if branch_id != MAIN_BRANCH:  # the only one until conversations can fork
				raise DirectError("not_found", "Branch not found.")
			known = _find(conn, "d.profile_id = ? AND d.request_id = ?", profile_id, request_id)
			if known:
				same = (known["provider"], known["text"], known["revision"] - 1) == (provider, text, revision)
				if not same or session_id not in (known["requested_session"], known["session_id"]):
					raise DirectError("conflict", "That request was already used for another message.")
				return _ticket(conn, known)
			current = _revision(conn, session_id) if session_id else 0
			if session_id and self._store.is_busy(session_id):
				raise DirectError("busy", "Another reply is still open in this conversation.", current)
			if revision != current:
				raise DirectError("conflict", "The conversation has changed.", current)
			target = session_id or new_id()
			if not session_id:
				conn.execute("INSERT INTO sessions (id, started_at) VALUES (?, ?)", (target, time.time()))
			conn.execute(
				"UPDATE sessions SET provider = ?, fallback_from = NULL WHERE id = ? AND provider IS NOT ?",
				(provider, target, provider),
			)
			resume_ref, seen = _resume(conn, target, profile_id, provider)
			turn = Turn(new_id(), target, time.time(), "user", text, input_mode="text")
			self._store.insert_turn(turn)
			conn.execute(
				"""INSERT INTO direct_turns (turn_id, session_id, profile_id, request_id, requested_session,
					provider, revision, resume_ref, seen_revision, state)
					VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'running')""",
				(turn.id, target, profile_id, request_id, session_id, provider, current + 1, resume_ref, seen),
			)
			return _ticket(conn, _get(conn, turn.id))

	def finish(self, turn_id: str, revision: int, status: str, text: str, native_ref: str | None) -> Receipt:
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
					Turn(reply_id, row["session_id"], time.time(), "bt", text, compute=row["provider"])
				)
			return _close(conn, row, status, reply_id, None if reply_id else text, native_ref)

	def cancel(self, turn_id: str) -> Receipt:
		"""End an open turn without a reply. A turn that already ended keeps its receipt."""
		with self._store.transaction() as conn:
			row = _get(conn, turn_id)
			return _close(conn, row, "cancelled") if row["state"] == "running" else _receipt(row)

	def status(self, profile_id: str, *, request_id: str | None = None, session_id: str | None = None) -> Status:
		"""One of this profile's requests, or a conversation with this profile's open turn, if any."""
		with self._store.transaction() as conn:
			if request_id is not None:
				row = _find(conn, "d.profile_id = ? AND d.request_id = ?", profile_id, request_id)
				if row is None:
					raise DirectError("not_found", "No such turn.")
			else:
				row = _find(
					conn, "d.session_id = ? AND d.profile_id = ? AND d.state = 'running'", session_id, profile_id
				)
			target = row["session_id"] if row else session_id
			ended = row and row["state"] != "running"
			return Status(
				target, MAIN_BRANCH, _revision(conn, target), _ticket(conn, row) if row else None, _receipt(row) if ended else None
			)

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


def _revision(conn: sqlite3.Connection, session_id: str) -> int:
	row = conn.execute(
		"SELECT (SELECT COUNT(*) FROM turns WHERE session_id = s.id) FROM sessions s WHERE s.id = ?", (session_id,)
	).fetchone()
	if row is None:
		raise DirectError("not_found", "Conversation not found.")
	return row[0]


# Kept apart from provider_refs: Firefly must never resume a session that lives on the Mac.
def _resume(conn: sqlite3.Connection, session_id: str, profile_id: str, provider: str) -> tuple[str | None, int]:
	row = conn.execute(
		"""SELECT native_ref, final_revision FROM direct_turns WHERE session_id = ? AND profile_id = ?
			AND provider = ? AND native_ref IS NOT NULL ORDER BY final_revision DESC, rowid DESC LIMIT 1""",
		(session_id, profile_id, provider),
	).fetchone()
	return row or (None, 0)


# Counted back from the reserved message, so a late repeat gets the same history.
def _history(conn: sqlite3.Connection, row: dict) -> tuple[dict[str, str], ...]:
	kept: list[dict[str, str]] = []
	budget = HISTORY_BYTES
	for role, text in conn.execute(
		"""SELECT role, text FROM turns WHERE session_id = ?
			AND (ts, rowid) <= (SELECT ts, rowid FROM turns WHERE id = ?)
			ORDER BY ts DESC, rowid DESC LIMIT ?""", (row["session_id"], row["turn_id"], HISTORY_TURNS),
	):
		budget -= len(text.encode())
		if kept and budget < 0:
			break
		kept.append({"role": role, "text": text})
	return tuple(reversed(kept))


def _ticket(conn: sqlite3.Connection, row: dict) -> Ticket:
	return Ticket(
		request_id=row["request_id"], turn_id=row["turn_id"], session_id=row["session_id"], branch_id=MAIN_BRANCH,
		revision=row["revision"], provider=row["provider"], profile_id=row["profile_id"], state=row["state"],
		history=_history(conn, row), resume_ref=row["resume_ref"], seen_revision=row["seen_revision"],
	)


def _receipt(row: dict) -> Receipt:
	return Receipt(row["turn_id"], row["session_id"], MAIN_BRANCH, row["state"], row["final_revision"], row["reply_id"])


def _close(
	conn: sqlite3.Connection, row: dict, state: str,
	reply_id: str | None = None, partial: str | None = None, native_ref: str | None = None,
) -> Receipt:
	conn.execute(
		"""UPDATE direct_turns SET state = ?, reply_id = ?, partial = ?, native_ref = ?, final_revision = ?
			WHERE turn_id = ?""",
		(state, reply_id, partial, native_ref, _revision(conn, row["session_id"]), row["turn_id"]),
	)
	return _receipt(_get(conn, row["turn_id"]))
