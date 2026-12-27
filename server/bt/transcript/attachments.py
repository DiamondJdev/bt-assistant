"""Files sent with messages: who may use each one, and the bytes behind it.

A record belongs to the app that uploaded it until a message names it, and to that message's conversation from
then on. The bytes sit beside the database under their own SHA-256, so copies of a conversation share a file, and
nothing a client sends ever becomes part of a path.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sqlite3
import tempfile
import time
import uuid
from collections.abc import AsyncIterator, Iterable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from bt.transcript.branches import PATH

if TYPE_CHECKING:
	from bt.transcript.store import TranscriptStore

FOLDER = "attachments"  # beside the database, and beside each backup
MAX_BYTES = 10_000_000
MAX_PER_TURN = 10
KEEP_UNCLAIMED_SECS = 7 * 24 * 3600
STALE_PART_SECS = 24 * 3600

SCHEMA = """
CREATE TABLE IF NOT EXISTS attachments (
	id TEXT PRIMARY KEY,         -- made by the app
	profile_id TEXT NOT NULL,    -- the app that uploaded it
	session_id TEXT REFERENCES sessions(id),  -- NULL until a message names it
	name TEXT NOT NULL,          -- a label only
	media_type TEXT,             -- found in the bytes; NULL until they arrive
	size INTEGER NOT NULL,
	sha256 TEXT NOT NULL,        -- also the file's name
	state TEXT NOT NULL,         -- 'uploading' | 'ready'
	revision INTEGER NOT NULL,
	created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_attachments_sha ON attachments(sha256);

CREATE TABLE IF NOT EXISTS turn_attachments (
	turn_id TEXT NOT NULL REFERENCES turns(id),
	attachment_id TEXT NOT NULL REFERENCES attachments(id),
	position INTEGER NOT NULL,
	PRIMARY KEY (turn_id, attachment_id)
);
"""

_SHOWN = ("id", "name", "media_type", "size", "sha256")
_COLUMNS = ", ".join(f"a.{name}" for name in _SHOWN)


class Refused(Exception):
	"""An upload BT won't take. The message is for the owner."""

	def __init__(self, status: int, message: str) -> None:
		super().__init__(message)
		self.status = status


@dataclass(frozen=True)
class Declared:
	"""What the app says it is about to send."""
	id: str
	name: str
	size: int
	sha256: str


def media_type(data: bytes) -> str | None:
	"""What the bytes are, of the kinds a model can be given, or None."""
	if data.startswith(b"\x89PNG\r\n\x1a\n"):
		return "image/png"
	if data.startswith(b"\xff\xd8\xff"):
		return "image/jpeg"
	if data.startswith((b"GIF87a", b"GIF89a")):
		return "image/gif"
	if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
		return "image/webp"
	try:
		text = data.decode()
	except UnicodeDecodeError:
		return None
	return None if any(c < " " and c not in "\t\n\r\f" for c in text) else "text/plain"


# -- uploading --


async def receive(store: TranscriptStore, profile_id: str, declared: Declared, chunks: AsyncIterator[bytes]) -> dict[str, Any]:
	"""Store one upload. The record comes first, so a repeat after an interruption is known to be the same file."""
	await asyncio.to_thread(_expect, store, profile_id, declared)
	# ponytail: held in memory, which MAX_BYTES bounds. Write it to disk as it arrives if files get much larger.
	data = bytearray()
	async for chunk in chunks:
		data += chunk
		if len(data) > declared.size:
			raise Refused(413, "That file is larger than the app said.")
	return await asyncio.to_thread(_keep, store, declared, bytes(data))


def _expect(store: TranscriptStore, profile_id: str, declared: Declared) -> None:
	with store.transaction() as conn:
		held = conn.execute("SELECT profile_id, sha256 FROM attachments WHERE id = ?", (declared.id,)).fetchone()
		if held and held != (profile_id, declared.sha256):
			raise Refused(409, "That upload ID was already used for another file.")
		if held:
			# It gets its seven days from the latest try.
			conn.execute("UPDATE attachments SET created_at = ? WHERE id = ?", (time.time(), declared.id))
			return
		conn.execute(
			"""INSERT INTO attachments (id, profile_id, name, size, sha256, state, revision, created_at)
				VALUES (?, ?, ?, ?, ?, 'uploading', 1, ?)""",
			(declared.id, profile_id, declared.name, declared.size, declared.sha256, time.time()),
		)


def _keep(store: TranscriptStore, declared: Declared, data: bytes) -> dict[str, Any]:
	digest = hashlib.sha256(data).hexdigest()
	if len(data) != declared.size or digest != declared.sha256:
		raise Refused(422, "That file didn't arrive whole. Try again.")
	kind = media_type(data)
	if kind is None:
		raise Refused(415, "BT can read text files and PNG, JPEG, GIF and WebP images.")
	write(store.attachments / digest, data)
	with store.transaction() as conn:
		conn.execute(
			"""UPDATE attachments SET state = 'ready', media_type = ?, size = ?, revision = revision + 1
				WHERE id = ? AND state = 'uploading'""", (kind, len(data), declared.id),
		)
		found = _rows(conn, f"SELECT {_COLUMNS}, a.state, a.revision FROM attachments a WHERE a.id = ?", declared.id)
	if not found:
		raise Refused(409, "That upload was removed. Try again.")
	return found[0]


def write(target: Path, data: bytes) -> None:
	"""Put a whole file in place, or nothing. Only this account can read it."""
	target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
	fd, part = tempfile.mkstemp(dir=target.parent, suffix=".part")
	try:
		with os.fdopen(fd, "wb") as file:
			file.write(data)
			file.flush()
			os.fsync(file.fileno())
		os.replace(part, target)
	finally:
		Path(part).unlink(missing_ok=True)


# -- using. Everything with a `conn` runs inside a transaction. --


def claim(conn: sqlite3.Connection, profile_id: str, session_id: str, turn_id: str, ids: Sequence[str]) -> bool:
	"""Attach files to a message. False if one is missing, unfinished or somebody else's; the caller then rolls back."""
	for position, attachment_id in enumerate(ids):
		usable = conn.execute(
			"""SELECT session_id IS NULL FROM attachments WHERE id = ? AND state = 'ready'
				AND (session_id = ? OR (session_id IS NULL AND profile_id = ?))""", (attachment_id, session_id, profile_id),
		).fetchone()
		if usable is None:
			return False
		if usable[0]:
			conn.execute("UPDATE attachments SET session_id = ?, revision = revision + 1 WHERE id = ?", (session_id, attachment_id))
		conn.execute("INSERT INTO turn_attachments VALUES (?, ?, ?)", (turn_id, attachment_id, position))
	return True


def of_turns(conn: sqlite3.Connection, turn_ids: Iterable[str]) -> dict[str, tuple[dict[str, Any], ...]]:
	"""Each turn's files in the order they were attached. Turns without any are left out."""
	found: dict[str, tuple[dict[str, Any], ...]] = {}
	for turn_id, *file in conn.execute(
		f"""SELECT l.turn_id, {_COLUMNS} FROM turn_attachments l JOIN attachments a ON a.id = l.attachment_id
			WHERE l.turn_id IN (SELECT value FROM json_each(?)) ORDER BY l.position""", (json.dumps(list(turn_ids)),),
	):
		found[turn_id] = (*found.get(turn_id, ()), dict(zip(_SHOWN, file)))
	return found


def on_path(conn: sqlite3.Connection, session_id: str, branch_id: str, turn_id: str) -> tuple[dict[str, Any], ...]:
	"""Every file on a branch's path up to and including a turn, oldest first. A Firefly job may read these and no others.

	Empty if the turn isn't on that path. `path()` says where the bytes are.
	"""
	rows = conn.execute(
		f"""{PATH} SELECT {_COLUMNS} FROM path p JOIN turn_attachments l ON l.turn_id = p.id
			JOIN attachments a ON a.id = l.attachment_id
			WHERE p.at <= (SELECT at FROM path WHERE id = :turn) GROUP BY a.id ORDER BY MIN(p.at), l.position""",
		{"session": session_id, "branch": branch_id, "turn": turn_id},
	).fetchall()
	return tuple(dict(zip(_SHOWN, row)) for row in rows)


def copy(conn: sqlite3.Connection, turns: Sequence[tuple[str, str]], session_id: str) -> None:
	"""Give a copied conversation its own records of the same files. `turns` pairs each old turn with its copy."""
	made: dict[str, str] = {}
	for old, new in turns:
		links = conn.execute("SELECT attachment_id, position FROM turn_attachments WHERE turn_id = ?", (old,)).fetchall()
		for attachment_id, position in links:
			if attachment_id not in made:
				made = {**made, attachment_id: str(uuid.uuid4())}
				conn.execute(
					"""INSERT INTO attachments SELECT ?, profile_id, ?, name, media_type, size, sha256, state, 1, ?
						FROM attachments WHERE id = ?""", (made[attachment_id], session_id, time.time(), attachment_id),
				)
			conn.execute("INSERT INTO turn_attachments VALUES (?, ?, ?)", (new, made[attachment_id], position))


# -- the files --


def path(store: TranscriptStore, attachment: dict[str, Any]) -> Path:
	return store.attachments / attachment["sha256"]


def readable(store: TranscriptStore, attachment_id: str, profile_id: str | None) -> dict[str, Any] | None:
	"""A finished file: a conversation's, or one this app has yet to send."""
	with store.transaction() as conn:
		found = _rows(
			conn, f"""SELECT {_COLUMNS} FROM attachments a WHERE a.id = ? AND a.state = 'ready'
				AND (a.session_id IS NOT NULL OR a.profile_id = ?)""", attachment_id, profile_id,
		)
	return found[0] if found else None


def sweep(store: TranscriptStore) -> None:
	"""Forget uploads nobody sent, then delete files no record uses."""
	now = time.time()
	with store.transaction() as conn:
		conn.execute("DELETE FROM attachments WHERE session_id IS NULL AND created_at < ?", (now - KEEP_UNCLAIMED_SECS,))
	if not store.attachments.is_dir():
		return
	for file in store.attachments.iterdir():
		if file.suffix == ".part":
			with suppress(FileNotFoundError):  # its upload just finished
				if now - file.stat().st_mtime > STALE_PART_SECS:
					file.unlink()
			continue
		# An upload makes its record before its file, so checking and deleting under one lock can't take a new one.
		with store.transaction() as conn:
			if not conn.execute("SELECT 1 FROM attachments WHERE sha256 = ?", (file.name,)).fetchone():
				file.unlink(missing_ok=True)


def _rows(conn: sqlite3.Connection, sql: str, *args: Any) -> list[dict[str, Any]]:
	cursor = conn.execute(sql, args)
	names = [column[0] for column in cursor.description]
	return [dict(zip(names, row)) for row in cursor.fetchall()]
