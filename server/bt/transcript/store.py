"""
Thin client to handle SQLite transcript storage.
Every turn's text, input mode, and processing info gets digested here
"""

from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

from bt.config import CONFIG
from bt.transcript import changes, pitches
from bt.llm.streaming import CUT_OFF_NOTICE

if TYPE_CHECKING:
	from pipecat.processors.aggregators.llm_context import LLMContextMessage

# DB Schema storing sessions and turns. We create an index on session_id+ts for efficient retrieval of recent turns
SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
	id TEXT PRIMARY KEY,
	started_at REAL NOT NULL,
	label TEXT,
	provider TEXT,               -- the conversation's chosen provider; NULL means BT_PROVIDER
	fallback_from TEXT           -- set when a fallback moved the conversation off this provider
);

CREATE TABLE IF NOT EXISTS turns (
	id TEXT PRIMARY KEY,
	session_id TEXT NOT NULL REFERENCES sessions(id),
	ts REAL NOT NULL,
	role TEXT NOT NULL,          -- 'user' | 'bt'
	text TEXT NOT NULL,
	input_mode TEXT,             -- 'voice_wake' | 'voice_ptt' | 'text' (user turns)
	compute TEXT,                -- 'claude' | 'ollama' | 'openai' (bt turns)
	context TEXT                 -- app context sent with a user turn; a record, never replayed
);

CREATE INDEX IF NOT EXISTS idx_turns_session ON turns(session_id, ts);

-- A provider's own id for a conversation, so a restarted server can resume it.
CREATE TABLE IF NOT EXISTS provider_refs (
	session_id TEXT NOT NULL REFERENCES sessions(id),
	provider TEXT NOT NULL,
	native_ref TEXT NOT NULL,
	updated_at REAL NOT NULL,
	seen_turn_id TEXT,           -- the last transcript turn this provider has seen
	PRIMARY KEY (session_id, provider)
);

-- Approval requests from a turn that waits for the answer. Rows with arguments are agent calls an older
-- server queued; transcript/actions.py turns those into pitches.
CREATE TABLE IF NOT EXISTS requests (
	id TEXT PRIMARY KEY,
	conversation_id TEXT REFERENCES sessions(id),
	provider TEXT NOT NULL,
	kind TEXT NOT NULL,
	summary TEXT NOT NULL,
	status TEXT NOT NULL,        -- 'pending' | 'resolved' | 'expired' | 'cancelled' | 'moved' (now an action)
	decision TEXT,
	created_at REAL NOT NULL,
	arguments TEXT
);

-- A turn the Mac app runs itself (transcript/direct.py): the reservation, then its receipt.
CREATE TABLE IF NOT EXISTS direct_turns (
	turn_id TEXT PRIMARY KEY REFERENCES turns(id),  -- the user's message
	session_id TEXT NOT NULL REFERENCES sessions(id),
	profile_id TEXT NOT NULL,    -- the installed app that owns the turn
	request_id TEXT NOT NULL,    -- the app's own id for the send
	requested_session TEXT NOT NULL,  -- '' when the send created the conversation
	provider TEXT NOT NULL,
	revision INTEGER NOT NULL,   -- turns in the conversation, this message included
	resume_ref TEXT,
	seen_revision INTEGER NOT NULL,
	state TEXT NOT NULL,         -- 'running' | 'completed' | 'failed' | 'interrupted' | 'cancelled'
	reply_id TEXT REFERENCES turns(id),
	partial TEXT,                -- what an unfinished reply had said; never shown as an answer
	native_ref TEXT,
	final_revision INTEGER,
	UNIQUE (profile_id, request_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_direct_running ON direct_turns(session_id) WHERE state = 'running';

-- What each app command did (transcript/commands.py), so a repeat gets the same answer.
CREATE TABLE IF NOT EXISTS command_receipts (
	profile_id TEXT NOT NULL,
	request_id TEXT NOT NULL,
	name TEXT NOT NULL,
	fingerprint TEXT NOT NULL,   -- a hash of the command's name and fields
	result TEXT NOT NULL,
	created_at REAL NOT NULL,
	PRIMARY KEY (profile_id, request_id)
);
"""

# Data Class for a single turn in a session.
#
# A 'turn' is a single user or assistant message,
# with its situation metadata (session, role, timestamp, etc.)
@dataclass
class Turn:
	id: str
	session_id: str
	ts: float
	role: str
	text: str
	input_mode: str | None = None
	compute: str | None = None
	context: str | None = None


@dataclass(frozen=True)
class RequestRow:
	id: str
	conversation_id: str | None
	provider: str
	kind: str
	summary: str
	status: str
	decision: str | None
	created_at: float
	arguments: str | None = None  # JSON, queued agent calls only

	# What clients see; queued arguments stay on the server.
	def wire(self) -> dict:
		return {k: v for k, v in self.__dict__.items() if k != "arguments"}


# A request's revisions in the change feed: it settles once.
REQUEST_PENDING, REQUEST_SETTLED = 1, 2
_REQUEST_COLUMNS = "id, conversation_id, provider, kind, summary, status, decision, created_at, arguments"


class TranscriptStore:
	def __init__(self, db_path: str):
		Path(db_path).parent.mkdir(parents=True, exist_ok=True)
		self._conn = sqlite3.connect(db_path, check_same_thread=False)
		# The connection is shared across threads (HTTP handlers and the voice
		# pipeline), so every statement below runs under _lock. WAL lets readers
		# proceed while a write is in flight.
		self._lock = threading.Lock()
		self._busy: set[str] = set()
		self._listeners: tuple[Callable[[], None], ...] = ()
		self._conn.execute("PRAGMA foreign_keys=ON")
		self._conn.execute("PRAGMA journal_mode=WAL")
		self._conn.executescript(SCHEMA + pitches.SCHEMA)
		columns = {row[1] for row in self._conn.execute("PRAGMA table_info(turns)")}
		if "context" not in columns:
			self._conn.execute("ALTER TABLE turns ADD COLUMN context TEXT")
		self._migrate_providers()
		changes.open_feed(self._conn)
		self._conn.commit()

	# Phase 5 columns for databases made before them. An old ref saw up to its provider's last reply.
	def _migrate_providers(self) -> None:
		session_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(sessions)")}
		for column in ("provider", "fallback_from"):
			if column not in session_columns:
				self._conn.execute(f"ALTER TABLE sessions ADD COLUMN {column} TEXT")
		ref_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(provider_refs)")}
		if "seen_turn_id" not in ref_columns:
			self._conn.execute("ALTER TABLE provider_refs ADD COLUMN seen_turn_id TEXT")
			self._conn.execute("""UPDATE provider_refs SET seen_turn_id = (
				SELECT id FROM turns WHERE session_id = provider_refs.session_id AND role = 'bt'
				AND compute = provider_refs.provider ORDER BY ts DESC, rowid DESC LIMIT 1)""")

	def close(self) -> None:
		with self._lock:
			self._conn.close()

	# One atomic write: everything commits together or not at all. Listeners hear about it if the feed moved.
	@contextmanager
	def transaction(self) -> Iterator[sqlite3.Connection]:
		with self._lock:
			before = changes.head(self._conn)
			with self._conn:
				yield self._conn
			moved = changes.head(self._conn) != before
		if moved:
			for listener in self._listeners:
				listener()

	# `fn` runs after each commit that moves the change feed, on the writer's thread. Returns the way to stop.
	def listen(self, fn: Callable[[], None]) -> Callable[[], None]:
		with self._lock:
			self._listeners = (*self._listeners, fn)

		def stop() -> None:
			with self._lock:
				self._listeners = tuple(each for each in self._listeners if each is not fn)

		return stop

	# Call inside transaction(). True while a socket's lease or the Mac app's open turn holds it.
	def is_busy(self, session_id: str) -> bool:
		return session_id in self._busy or self._conn.execute(
			"SELECT 1 FROM direct_turns WHERE session_id = ? AND state = 'running'", (session_id,)
		).fetchone() is not None

	@contextmanager
	def conversation(self, session_id: str):
		# shortcut: leases are process-local; run one server worker.
		with self._lock:
			self._require_session(session_id)
			if self.is_busy(session_id):
				raise RuntimeError("Conversation is busy")
			self._busy.add(session_id)
		try:
			yield
		finally:
			with self._lock:
				self._busy.discard(session_id)

	def _require_session(self, session_id: str) -> None:
		if not self._conn.execute("SELECT 1 FROM sessions WHERE id = ?", (session_id,)).fetchone():
			raise KeyError(session_id)

	def list_sessions(self) -> list[dict]:
		with self._lock:
			rows = self._conn.execute(f"""
				SELECT s.id, COALESCE(s.label,
					(SELECT substr(text, 1, 80) FROM turns WHERE session_id=s.id ORDER BY ts, rowid LIMIT 1),
					'New conversation'),
				COALESCE((SELECT MAX(ts) FROM turns WHERE session_id=s.id), s.started_at) AS updated,
				s.provider, s.fallback_from
				FROM sessions s WHERE {pitches.IN_CHAT} ORDER BY updated DESC LIMIT 50
			""").fetchall()
		return [
			dict(id=row[0], label=row[1], updated_at=row[2], provider=row[3], fallback_from=row[4]) for row in rows
		]

	def conversation_provider(self, session_id: str) -> tuple[str | None, str | None]:
		with self._lock:
			row = self._conn.execute("SELECT provider, fallback_from FROM sessions WHERE id = ?", (session_id,)).fetchone()
		if row is None:
			raise KeyError(session_id)
		return row[0], row[1]

	def set_conversation_provider(self, session_id: str, provider: str, fallback_from: str | None = None) -> None:
		with self._lock:
			self._conn.execute(
				"UPDATE sessions SET provider = ?, fallback_from = ? WHERE id = ?", (provider, fallback_from, session_id)
			)
			self._conn.commit()

	def new_session(self, label: str | None = None) -> str:
		session_id = str(uuid.uuid4())
		with self.transaction() as conn:
			conn.execute(
				"INSERT INTO sessions (id, started_at, label) VALUES (?, ?, ?)",
				(session_id, time.time(), label),
			)
			changes.record(conn, "branch", changes.branch_key(session_id), 0)
		return session_id

	def add_turn(
		self,
		session_id: str,
		role: str,
		text: str,
		input_mode: str | None = None,
		compute: str | None = None,
		context: str | None = None,
	) -> Turn:
		turn = Turn(
			id=str(uuid.uuid4()),
			session_id=session_id,
			ts=time.time(),
			role=role,
			text=text,
			input_mode=input_mode,
			compute=compute,
			context=context,
		)
		with self.transaction():
			self.insert_turn(turn)
		return turn

	# Call inside transaction().
	def insert_turn(self, turn: Turn) -> None:
		self._conn.execute(
			"""INSERT INTO turns (id, session_id, ts, role, text, input_mode, compute, context)
					VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
			(turn.id, turn.session_id, turn.ts, turn.role, turn.text, turn.input_mode, turn.compute, turn.context),
		)
		count = self._conn.execute("SELECT COUNT(*) FROM turns WHERE session_id = ?", (turn.session_id,)).fetchone()[0]
		changes.record(self._conn, "branch", changes.branch_key(turn.session_id), count)

	# Returns the most recent 'limit' turns for a given session with session id equal to 'session_id'
	def history(self, session_id: str, limit: int = 200) -> list[Turn]:
		with self._lock:
			self._require_session(session_id)
			rows = self._conn.execute(
				"""SELECT id, session_id, ts, role, text, input_mode, compute, context
						FROM turns WHERE session_id = ? ORDER BY ts DESC, rowid DESC LIMIT ?""", (session_id, limit),
			).fetchall()
		return [Turn(*row) for row in reversed(rows)]

	_TURN_COLUMNS = "id, session_id, ts, role, text, input_mode, compute, context"

	# Turns after turn_id's position (ts, rowid), oldest first, at most the newest `limit`.
	# An id that is None or not in this conversation means from the start.
	def turns_after(self, session_id: str, turn_id: str | None, limit: int) -> list[Turn]:
		with self._lock:
			after = None
			if turn_id is not None:
				after = self._conn.execute(
					"SELECT ts, rowid FROM turns WHERE id = ? AND session_id = ?", (turn_id, session_id)
				).fetchone()
			where, args = ("AND (ts, rowid) > (?, ?)", after) if after else ("", ())
			rows = self._conn.execute(
				f"""SELECT {self._TURN_COLUMNS} FROM turns WHERE session_id = ? {where}
					ORDER BY ts DESC, rowid DESC LIMIT ?""", (session_id, *args, limit),
			).fetchall()
		return [Turn(*row) for row in reversed(rows)]

	# Turns at positions max(1, at - count + 1)..at, counted from 1 at the first turn, oldest first.
	def turns_upto(self, session_id: str, at: int, count: int) -> list[Turn]:
		first = max(1, at - count + 1)
		with self._lock:
			rows = self._conn.execute(
				f"""SELECT {self._TURN_COLUMNS} FROM turns WHERE session_id = ?
					ORDER BY ts, rowid LIMIT ? OFFSET ?""", (session_id, max(0, at - first + 1), first - 1),
			).fetchall()
		return [Turn(*row) for row in rows]

	def turn_count(self, session_id: str) -> int:
		with self._lock:
			return self._conn.execute("SELECT COUNT(*) FROM turns WHERE session_id = ?", (session_id,)).fetchone()[0]

	# A turn's position, counted from 1 at the conversation's first turn; None if it isn't there.
	def turn_position(self, session_id: str, turn_id: str) -> int | None:
		with self._lock:
			row = self._conn.execute(
				"""SELECT COUNT(*) FROM turns t, turns x WHERE x.id = ? AND x.session_id = ?
					AND t.session_id = x.session_id AND (t.ts, t.rowid) <= (x.ts, x.rowid)""", (turn_id, session_id),
			).fetchone()
		return row[0] or None

	def seen_turn(self, session_id: str, provider: str) -> str | None:
		with self._lock:
			row = self._conn.execute(
				"SELECT seen_turn_id FROM provider_refs WHERE session_id = ? AND provider = ?", (session_id, provider)
			).fetchone()
		return row[0] if row else None

	def native_ref(self, session_id: str, provider: str) -> str | None:
		with self._lock:
			row = self._conn.execute(
				"SELECT native_ref FROM provider_refs WHERE session_id = ? AND provider = ?", (session_id, provider)
			).fetchone()
		return row[0] if row else None

	# None forgets the ref, and the last-seen marker with it.
	def set_native_ref(
		self, session_id: str, provider: str, ref: str | None, seen_turn_id: str | None = None
	) -> None:
		with self._lock:
			if ref is None:
				self._conn.execute(
					"DELETE FROM provider_refs WHERE session_id = ? AND provider = ?", (session_id, provider)
				)
			else:
				self._conn.execute(
					"""INSERT INTO provider_refs (session_id, provider, native_ref, updated_at, seen_turn_id)
						VALUES (?, ?, ?, ?, ?)
						ON CONFLICT (session_id, provider) DO UPDATE SET native_ref = excluded.native_ref,
						updated_at = excluded.updated_at, seen_turn_id = excluded.seen_turn_id""",
					(session_id, provider, ref, time.time(), seen_turn_id),
				)
			self._conn.commit()

	def add_request(self, row: RequestRow) -> None:
		with self.transaction() as conn:
			conn.execute(
				f"INSERT INTO requests ({_REQUEST_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
				tuple(row.__dict__.values()),
			)
			changes.record(conn, "request", row.id, REQUEST_PENDING)

	def get_request(self, request_id: str) -> RequestRow | None:
		with self._lock:
			row = self._conn.execute(f"SELECT {_REQUEST_COLUMNS} FROM requests WHERE id = ?", (request_id,)).fetchone()
		return RequestRow(*row) if row else None

	# Settles a pending row; returns the settled row, or None if it was not pending.
	def settle_request(self, request_id: str, status: str, decision: str | None) -> RequestRow | None:
		with self.transaction() as conn:
			changed = conn.execute(
				"UPDATE requests SET status = ?, decision = ? WHERE id = ? AND status = 'pending'",
				(status, decision, request_id),
			).rowcount
			if changed:
				changes.record(conn, "request", request_id, REQUEST_SETTLED)
		return self.get_request(request_id) if changed else None

	def pending_requests(self) -> list[RequestRow]:
		with self._lock:
			rows = self._conn.execute(
				f"SELECT {_REQUEST_COLUMNS} FROM requests WHERE status = 'pending' ORDER BY created_at, rowid"
			).fetchall()
		return [RequestRow(*row) for row in rows]

	# Live waits die with the process; queued agent calls keep waiting.
	def expire_pending(self) -> int:
		with self.transaction() as conn:
			expired = conn.execute(
				"UPDATE requests SET status = 'expired' WHERE status = 'pending' AND arguments IS NULL RETURNING id"
			).fetchall()
			for (request_id,) in expired:
				changes.record(conn, "request", request_id, REQUEST_SETTLED)
		return len(expired)

	# Same as history(), but formatted for an LLM chat call (role/content only)
	def as_chat_messages(self, session_id: str, limit: int = 50) -> list[LLMContextMessage]:
		"""Recent turns formatted for an LLM chat call (role/content only)."""
		turns = self.history(session_id, limit=limit)
		return cast(
			"list[LLMContextMessage]",
			[
				# The notice is for the user; a model that reads it as its own words may repeat it.
				{"role": "user" if t.role == "user" else "assistant", "content": t.text.removesuffix(CUT_OFF_NOTICE)}
				for t in turns
			],
		)


_STORE: TranscriptStore | None = None


# Shared by the HTTP gateway and the voice pipeline so both modalities read and
# write one transcript. Session ids are therefore interchangeable between them.
def get_store() -> TranscriptStore:
	global _STORE
	if _STORE is None:
		_STORE = TranscriptStore(CONFIG.db_path)
	return _STORE
