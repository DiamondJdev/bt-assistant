"""Changes to memories, which are files, under a command's receipt: the owner's edits, and what BT saves in a Mac chat.

The new text is saved with the receipt and written to the file right after the commit. If BT stops in between,
the next start finishes it. Nobody is given the receipt while the file still has its old words.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from bt.library import get_memory
from bt.transcript.direct import DirectError
from bt.transcript.store import TranscriptStore

log = logging.getLogger("bt.library")

NOT_WRITTEN = "BT can't write to its memory folder right now. It keeps your last change and will try again."


def plan(conn: sqlite3.Connection, memory_id: str, revision: str, words: tuple[str, str] | None) -> dict[str, Any]:
	"""Call inside the command's transaction. `words` are the new description and body, or None to delete."""
	if _is_waiting(conn, memory_id):
		raise DirectError("failed", NOT_WRITTEN)  # the file doesn't have the last edit yet
	memory = get_memory()
	found = memory.find(memory_id)
	if found is None:
		raise DirectError("not_found", "BT doesn't have that memory anymore.")
	if found.revision != revision:
		raise DirectError("conflict", "That memory changed since you opened it, so BT kept it as it is.")
	content = memory.corrected(found, *words) if words else None
	conn.execute("INSERT INTO memory_edits (memory_id, base, content) VALUES (?, ?, ?)", (memory_id, revision, content))
	# Every provider's own session may hold the old words from an earlier turn, so none is resumed.
	conn.execute("DELETE FROM provider_refs")
	return {"memory_id": memory_id}


def save(conn: sqlite3.Connection, name: str, description: str, body: str, type: str) -> dict[str, Any]:
	"""What `memory_write` does, for a turn on the Mac. Call inside the command's transaction."""
	if len(name) > 200 or len(description) > 2_000 or len(body) > 100_000:
		raise DirectError(
			"invalid", "That's too long. The most is 200 characters for the name, 2,000 for the description and 100,000 for the body."
		)
	memory = get_memory()
	try:
		memory_id, content = memory.drafted(name, description, body, type)
	except ValueError as exc:
		raise DirectError("invalid", str(exc)) from exc
	if _is_waiting(conn, memory_id):
		raise DirectError("failed", NOT_WRITTEN)
	conn.execute(
		"INSERT INTO memory_edits (memory_id, base, content) VALUES (?, ?, ?)", (memory_id, memory.revision(name), content)
	)
	return {"memory_id": memory_id}


@contextmanager
def settling(store: TranscriptStore) -> Iterator[None]:
	"""Around a command: nothing else changes memories meanwhile, and its edit is in the file at the end."""
	with get_memory().lock:
		_settle(store)  # an edit that couldn't be written comes first
		yield
		_settle(store)


def confirm(store: TranscriptStore, result: dict[str, Any]) -> None:
	"""Raises if the edit a receipt is for isn't in the file yet."""
	with store.transaction() as conn:
		if _is_waiting(conn, result["memory_id"]):
			raise DirectError("failed", NOT_WRITTEN)


def count(store: TranscriptStore) -> int | None:
	"""How many edits the owner has made. A provider session from before the last one may still hold old words.

	None while an edit isn't in its file yet: a session opened now reads the old words, so it serves one turn only.
	"""
	with store.transaction() as conn:
		if conn.execute("SELECT 1 FROM memory_edits").fetchone():
			return None
		return conn.execute("SELECT COUNT(*) FROM command_receipts WHERE name IN ('correct_memory', 'delete_memory')").fetchone()[0]


def _is_waiting(conn: sqlite3.Connection, memory_id: str) -> bool:
	return conn.execute("SELECT 1 FROM memory_edits WHERE memory_id = ?", (memory_id,)).fetchone() is not None


def recover(store: TranscriptStore) -> None:
	"""When BT starts, and when a turn finds an edit still waiting."""
	with get_memory().lock:
		_settle(store)


# One that can't be written keeps its row, and the rest go ahead.
def _settle(store: TranscriptStore) -> None:
	with store.transaction() as conn:
		waiting = conn.execute("SELECT id, memory_id, base, content FROM memory_edits ORDER BY id").fetchall()
	for edit_id, memory_id, base, content in waiting:
		try:
			if not get_memory().swap(memory_id, base, content):
				log.warning("a memory changed before BT could finish an edit, so the newer one stays")
		except OSError as exc:
			log.warning("memory edit not written error_type=%s", type(exc).__name__)
			continue
		with store.transaction() as conn:
			conn.execute("DELETE FROM memory_edits WHERE id = ?", (edit_id,))
			# A turn that began before now may have read the old words, however long ago the edit was asked for.
			conn.execute(
				"""UPDATE command_receipts SET created_at = ? WHERE rowid = (
					SELECT MAX(rowid) FROM command_receipts WHERE json_extract(result, '$.memory_id') = ?)""",
				(time.time(), memory_id),
			)
