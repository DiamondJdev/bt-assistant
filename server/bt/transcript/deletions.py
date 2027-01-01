"""Deleting a conversation, with everything that belongs to it.

Memories stay, and so do copies made from it, commands' receipts, and what its jobs asked for in Inbox.
The session files that the Claude and Codex CLIs keep for themselves stay too.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

from bt.transcript import attachments, branches, changes
from bt.transcript.direct import DirectError
from bt.transcript.inbox import INBOX
from bt.transcript.jobs import OPEN
from bt.transcript.store import TranscriptStore

log = logging.getLogger("bt.transcript")

MAKING_A_CHANGE = "BT is making a change you approved in this chat. Delete it when that's done."
STILL_WORKING = "BT couldn't stop this chat's work in time. Try again."
ASKS_FOR_A_JOB = "A job in another chat needs this. Decide it in Inbox, or cancel that job first."

_OPEN = ", ".join(f"'{state}'" for state in OPEN)
_ACTIONS = "SELECT id FROM actions WHERE pitch_id = :id"
_TURNS = "SELECT id FROM turns WHERE session_id = :id"
_JOBS = "SELECT id FROM jobs WHERE session_id = :id"
# What apps hold, by the feed's names for it.
_SHARED = {
	"branch": f"SELECT id || '/{branches.MAIN_BRANCH}' FROM sessions WHERE id = :id "
	"UNION ALL SELECT session_id || '/' || branch_id FROM branches WHERE session_id = :id",
	"chat": "SELECT object_id FROM changes WHERE kind = 'chat' AND object_id = :id",
	"request": "SELECT id FROM requests WHERE conversation_id = :id",
	"pitch": "SELECT id FROM pitches WHERE id = :id",
	"action": _ACTIONS,
	"job": _JOBS,
}
# In the order the foreign keys allow.
_ROWS = (
	f"action_links WHERE session_id = :id OR action_id IN ({_ACTIONS})",
	"actions WHERE pitch_id = :id",
	"pitches WHERE id = :id",
	"jobs WHERE session_id = :id",
	"requests WHERE conversation_id = :id",
	"provider_refs WHERE session_id = :id",
	"direct_turns WHERE session_id = :id",
	f"turn_attachments WHERE turn_id IN ({_TURNS})",
	"attachments WHERE session_id = :id",
	"branches WHERE session_id = :id",
	"turns WHERE session_id = :id",
	"sessions WHERE id = :id",
)


# Call inside a transaction. Stop the conversation's work first (gateway/stopping.py).
def erase(conn: sqlite3.Connection, session_id: str) -> None:
	if (no := refusal(conn, session_id)) is not None:
		raise no
	if _any(conn, f"SELECT 1 WHERE is_leased(:id) OR EXISTS (SELECT 1 FROM jobs WHERE session_id = :id AND state IN ({_OPEN}))", session_id):
		raise DirectError("busy", STILL_WORKING)
	for kind, ids in _SHARED.items():
		for (object_id,) in conn.execute(ids, {"id": session_id}).fetchall():
			held = conn.execute("SELECT revision FROM changes WHERE kind = ? AND object_id = ?", (kind, object_id)).fetchone()
			# Apps ignore a revision they already have.
			changes.record(conn, kind, object_id, (held[0] if held else 0) + 1, deleted=True)
	for each in _ROWS:
		conn.execute(f"DELETE FROM {each}", {"id": session_id})


def refusal(conn: sqlite3.Connection, session_id: str) -> DirectError | None:
	"""Why it can't be deleted, whatever is stopped first."""
	if session_id == INBOX:
		return DirectError("invalid", "Inbox can't be deleted.")
	if not _any(conn, "SELECT 1 FROM sessions WHERE id = :id", session_id):
		return DirectError("not_found", "BT doesn't have that conversation.")
	# One the owner approved here, or for a job from here.
	if _any(conn, f"SELECT 1 FROM actions WHERE state = 'running' AND (pitch_id = :id OR job_id IN ({_JOBS}))", session_id):
		return DirectError("busy", MAKING_A_CHANGE)
	# Without its answer that job would start over.
	if _any(conn, f"SELECT 1 FROM actions a JOIN jobs j ON j.id = a.job_id WHERE a.pitch_id = :id AND j.state IN ({_OPEN})", session_id):
		return DirectError("invalid", ASKS_FOR_A_JOB)
	return None


def _any(conn: sqlite3.Connection, sql: str, session_id: str) -> bool:
	return conn.execute(sql, {"id": session_id}).fetchone() is not None


@contextmanager
def sweeping(store: TranscriptStore) -> Iterator[None]:
	"""Afterwards, removes the files that no conversation has any more. The next start tries again if that fails."""
	yield
	try:
		attachments.sweep(store)
	except (OSError, sqlite3.Error) as exc:
		log.warning("files of a deleted conversation left error_type=%s", type(exc).__name__)
