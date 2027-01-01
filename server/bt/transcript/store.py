"""
Thin client to handle SQLite transcript storage.
Every turn's text, input mode, and processing info gets digested here
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from bt.config import CONFIG
from bt.transcript import attachments, branches, changes, inbox, job_table, pitches, schedule_table, search
from bt.transcript.branches import MAIN_BRANCH, PATH
from bt.llm.streaming import CUT_OFF_NOTICE

if TYPE_CHECKING:
	from pipecat.processors.aggregators.llm_context import LLMContextMessage

PROVIDER_REFS = """
CREATE TABLE IF NOT EXISTS provider_refs (
	session_id TEXT NOT NULL REFERENCES sessions(id),
	provider TEXT NOT NULL,
	native_ref TEXT NOT NULL,
	updated_at REAL NOT NULL,
	seen_turn_id TEXT,           -- the last transcript turn this provider has seen
	branch_id TEXT NOT NULL DEFAULT 'main',
	PRIMARY KEY (session_id, branch_id, provider)
);
"""

# DB Schema storing sessions and turns. We create an index on session_id+ts for efficient retrieval of recent turns
SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
	id TEXT PRIMARY KEY,
	started_at REAL NOT NULL,
	label TEXT,
	provider TEXT,               -- the conversation's chosen provider; NULL means BT_PROVIDER
	fallback_from TEXT,          -- set when a fallback moved the conversation off this provider
	active_branch TEXT NOT NULL DEFAULT 'main'  -- where the last message went (transcript/branches.py)
);

CREATE TABLE IF NOT EXISTS turns (
	id TEXT PRIMARY KEY,
	session_id TEXT NOT NULL REFERENCES sessions(id),
	ts REAL NOT NULL,
	role TEXT NOT NULL,          -- 'user' | 'bt'
	text TEXT NOT NULL,
	input_mode TEXT,             -- 'voice_wake' | 'voice_ptt' | 'text' | 'button', for a Yes or No in Inbox (user turns)
	compute TEXT,                -- 'claude' | 'ollama' | 'openai' (bt turns)
	context TEXT,                -- app context sent with a user turn; a record, never replayed
	branch_id TEXT NOT NULL DEFAULT 'main',
	quoted_turn_id TEXT,         -- the Inbox message this one answers
	steps TEXT                   -- what BT did for a reply, as JSON: kinds, tool names and results, nothing they held
);

CREATE INDEX IF NOT EXISTS idx_turns_session ON turns(session_id, ts);

-- A provider's own id for one branch of a conversation, so a restarted server can resume it.
""" + PROVIDER_REFS + """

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
	revision INTEGER NOT NULL,   -- turns on the branch's path, this message included
	resume_ref TEXT,
	seen_revision INTEGER NOT NULL,
	state TEXT NOT NULL,         -- 'running' | 'completed' | 'failed' | 'interrupted' | 'cancelled'
	reply_id TEXT REFERENCES turns(id),
	partial TEXT,                -- what an unfinished reply had said; never shown as an answer
	native_ref TEXT,
	final_revision INTEGER,
	branch_id TEXT NOT NULL DEFAULT 'main',         -- where the message is, and where the reply goes
	requested_branch TEXT NOT NULL DEFAULT 'main',  -- the branch the send named
	forked INTEGER NOT NULL DEFAULT 0,              -- 1 when the send made branch_id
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
	created_at REAL NOT NULL,    -- for a memory, when its file was written
	PRIMARY KEY (profile_id, request_id)
);

-- Memory files the owner has changed but BT hasn't written yet (transcript/memory_edits.py). Usually empty.
CREATE TABLE IF NOT EXISTS memory_edits (
	id INTEGER PRIMARY KEY,
	memory_id TEXT NOT NULL,
	base TEXT NOT NULL,          -- the file's revision the owner saw
	content TEXT                 -- the whole new file; NULL deletes it
);
"""

# Made after the columns they need have been added. All but the first are foreign keys that SQLite looks up for each
# message, file or action it deletes.
INDEXES = """
CREATE INDEX IF NOT EXISTS idx_actions_job ON actions(job_id);
CREATE INDEX IF NOT EXISTS idx_direct_reply ON direct_turns(reply_id);
CREATE INDEX IF NOT EXISTS idx_branches_fork ON branches(fork_turn_id);
CREATE INDEX IF NOT EXISTS idx_jobs_turn ON jobs(turn_id);
CREATE INDEX IF NOT EXISTS idx_jobs_result ON jobs(result_turn_id);
CREATE INDEX IF NOT EXISTS idx_turn_attachments_file ON turn_attachments(attachment_id);
CREATE INDEX IF NOT EXISTS idx_action_links_action ON action_links(action_id);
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
	branch_id: str = MAIN_BRANCH
	attachments: tuple[dict[str, Any], ...] = ()  # filled in when read; begin claims them
	steps: tuple[dict[str, Any], ...] = ()  # each with its kind, name and whether it worked
	quoted_turn_id: str | None = None  # in Inbox, the message this one answers


@dataclass
class ShownTurn(Turn):
	alternatives: tuple[str, ...] = ()  # the branch of every version of this turn, when there are several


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


_REF = """session_id = ?1 AND provider = ?2
	AND branch_id = (SELECT active_branch FROM sessions WHERE id = ?1)"""

# A request's revisions in the change feed: it settles once.
REQUEST_PENDING, REQUEST_SETTLED = 1, 2
_REQUEST_COLUMNS = "id, conversation_id, provider, kind, summary, status, decision, created_at, arguments"


class TranscriptStore:
	def __init__(self, db_path: str):
		Path(db_path).parent.mkdir(parents=True, exist_ok=True)
		self.attachments = Path(db_path).parent / attachments.FOLDER
		self._conn = sqlite3.connect(db_path, check_same_thread=False)
		# The connection is shared across threads (HTTP handlers and the voice
		# pipeline), so every statement below runs under _lock. WAL lets readers
		# proceed while a write is in flight.
		self._lock = threading.Lock()
		self._busy: dict[str, asyncio.Task | None] = {}  # each leased conversation, and the task that holds it
		self._listeners: tuple[Callable[[], None], ...] = ()
		# So a transaction can ask, under the same lock that leases are taken with.
		self._conn.create_function("is_leased", 1, self.is_leased)
		self._conn.execute("PRAGMA foreign_keys=ON")
		self._conn.execute("PRAGMA journal_mode=WAL")
		self._conn.executescript(
			SCHEMA + branches.SCHEMA + pitches.SCHEMA + job_table.SCHEMA + schedule_table.SCHEMA + attachments.SCHEMA + inbox.SCHEMA
		)
		self._add_columns("turns", context="TEXT", steps="TEXT", quoted_turn_id="TEXT")
		self._add_columns("actions", job_id="TEXT")
		self._add_columns("pitches", turn_id="TEXT", reported="REAL")
		self._add_columns(
			"jobs", step_log="TEXT NOT NULL DEFAULT '[]'", kind="TEXT NOT NULL DEFAULT 'delegated'", decides_upto="REAL",
			silent="INTEGER NOT NULL DEFAULT 0", schedule_id="TEXT", attempts="INTEGER NOT NULL DEFAULT 0",
			told_waiting="INTEGER NOT NULL DEFAULT 0",
		)
		self._migrate_providers()
		self._migrate_branches()
		self._conn.executescript(INDEXES)
		changes.open_feed(self._conn)
		inbox.catch_up(self._conn)
		self._conn.commit()

	def _add_columns(self, table: str, **wanted: str) -> None:
		have = {row[1] for row in self._conn.execute(f"PRAGMA table_info({table})")}
		for name, kind in wanted.items():
			if name not in have:
				self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")

	# Everything written before branches is on main, which the defaults say without touching a row.
	def _migrate_branches(self) -> None:
		on_main = "TEXT NOT NULL DEFAULT 'main'"
		self._add_columns("sessions", active_branch=on_main)
		self._add_columns("turns", branch_id=on_main)
		self._add_columns("direct_turns", branch_id=on_main, requested_branch=on_main, forked="INTEGER NOT NULL DEFAULT 0")
		if "branch_id" in {row[1] for row in self._conn.execute("PRAGMA table_info(provider_refs)")}:
			return
		# The branch joins the primary key, which only a new table can do.
		self._conn.commit()
		with self._conn:
			self._conn.execute("BEGIN")
			self._conn.execute("ALTER TABLE provider_refs RENAME TO old_provider_refs")
			self._conn.execute(PROVIDER_REFS)
			self._conn.execute("""INSERT INTO provider_refs (session_id, provider, native_ref, updated_at, seen_turn_id)
				SELECT session_id, provider, native_ref, updated_at, seen_turn_id FROM old_provider_refs""")
			self._conn.execute("DROP TABLE old_provider_refs")

	# Phase 5 columns for databases made before them. An old ref saw up to its provider's last reply.
	def _migrate_providers(self) -> None:
		self._add_columns("sessions", provider="TEXT", fallback_from="TEXT")
		ref_columns = {row[1] for row in self._conn.execute("PRAGMA table_info(provider_refs)")}
		if "seen_turn_id" not in ref_columns:
			self._conn.execute("ALTER TABLE provider_refs ADD COLUMN seen_turn_id TEXT")
			self._conn.execute("""UPDATE provider_refs SET seen_turn_id = (
				SELECT id FROM turns WHERE session_id = provider_refs.session_id AND role = 'bt'
				AND compute = provider_refs.provider ORDER BY ts DESC, rowid DESC LIMIT 1)""")

	def close(self) -> None:
		with self._lock:
			self._conn.close()

	def check(self) -> None:
		"""Raises if the database can't be read."""
		with self._lock:
			self._conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()

	# One atomic write: everything commits together or not at all. Listeners hear about it if the feed moved.
	@contextmanager
	def transaction(self) -> Iterator[sqlite3.Connection]:
		with self._lock:
			before = changes.head(self._conn)
			with self._conn:
				yield self._conn
			moved = changes.head(self._conn) != before
		if moved:
			self.wake()

	# Tells listeners to look again. A conversation can become free without anything in the feed moving.
	def wake(self) -> None:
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

	def is_leased(self, session_id: str) -> bool:
		return session_id in self._busy

	def holder(self, session_id: str) -> asyncio.Task | None:
		"""The task to cancel to end a reply on this server."""
		return self._busy.get(session_id)

	@contextmanager
	def conversation(self, session_id: str):
		task = None
		with suppress(RuntimeError):  # no event loop on this thread
			task = asyncio.current_task()
		# shortcut: leases are process-local; run one server worker.
		with self._lock:
			if session_id == inbox.INBOX:
				raise KeyError(session_id)  # not a chat: jobs answer there
			self._require_session(session_id)
			if self.is_busy(session_id):
				raise RuntimeError("Conversation is busy")
			self._busy[session_id] = task
		try:
			yield
		finally:
			with self._lock:
				self._busy.pop(session_id, None)
			self.wake()

	def _require_session(self, session_id: str) -> None:
		if not self._conn.execute("SELECT 1 FROM sessions WHERE id = ?", (session_id,)).fetchone():
			raise KeyError(session_id)

	def list_sessions(self, query: str = "", limit: int = 50) -> list[dict]:
		"""The newest conversations, or the newest that mention `query`."""
		with self._lock:
			return search.matching(self._conn, query, limit) if query else search.listed(self._conn, limit)

	def active_branch(self, session_id: str) -> str:
		with self._lock:
			return branches.active(self._conn, session_id)

	# Call under the lock. The branch asked for, or the active one. Raises KeyError if there is no such branch.
	def _branch(self, session_id: str, branch_id: str | None) -> str:
		self._require_session(session_id)
		if branch_id is not None and not branches.exists(self._conn, session_id, branch_id):
			raise KeyError(branch_id)
		return branch_id or branches.active(self._conn, session_id)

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
		steps: tuple[dict[str, Any], ...] = (),
	) -> Turn:
		"""Add a turn to the active branch."""
		with self.transaction() as conn:
			turn = Turn(
				id=str(uuid.uuid4()),
				session_id=session_id,
				ts=time.time(),
				role=role,
				text=text,
				input_mode=input_mode,
				compute=compute,
				context=context,
				branch_id=branches.active(conn, session_id),
				steps=steps,
			)
			self.insert_turn(turn)
		return turn

	# Call inside transaction().
	def insert_turn(self, turn: Turn) -> None:
		self._conn.execute(
			f"""INSERT INTO turns ({self._TURN_COLUMNS})
					VALUES (:id, :session_id, :ts, :role, :text, :input_mode, :compute, :context, :branch_id, :steps, :quoted_turn_id)""",
			asdict(turn) | {"steps": json.dumps(turn.steps) if turn.steps else None},
		)
		count = branches.revision(self._conn, turn.session_id, turn.branch_id)
		changes.record(self._conn, "branch", changes.branch_key(turn.session_id, turn.branch_id), count)

	_TURN_COLUMNS = "id, session_id, ts, role, text, input_mode, compute, context, branch_id, steps, quoted_turn_id"

	# Turns on a branch's path that match `where`, oldest first. Call under the lock.
	def _on_path(self, session_id: str, branch_id: str, where: str, **values: int | str) -> list[Turn]:
		rows = self._conn.execute(
			f"{PATH} SELECT {self._TURN_COLUMNS} FROM path WHERE {where} ORDER BY at",
			{"session": session_id, "branch": branch_id, **values},
		).fetchall()
		files = attachments.of_turns(self._conn, [row[0] for row in rows if row[3] == "user"])
		return [Turn(*row[:-2], files.get(row[0], ()), tuple(json.loads(row[-2] or "[]")), row[-1]) for row in rows]

	# Everything below reads the active branch unless branch_id names another. It can't move while a conversation is leased.

	# Returns the most recent 'limit' turns on a branch of a given session
	def history(self, session_id: str, limit: int = 200, *, branch_id: str | None = None) -> list[Turn]:
		with self._lock:
			branch = self._branch(session_id, branch_id)
			return self._on_path(session_id, branch, "at > (SELECT COUNT(*) FROM path) - :limit", limit=limit)

	# history(), with where each turn's other versions are
	def shown_history(self, session_id: str, branch_id: str | None = None, limit: int = 200) -> list[ShownTurn]:
		with self._lock:
			branch = self._branch(session_id, branch_id)
			turns = self._on_path(session_id, branch, "at > (SELECT COUNT(*) FROM path) - :limit", limit=limit)
			others = branches.alternatives(self._conn, session_id, branch)
		return [ShownTurn(**asdict(turn), alternatives=others.get(turn.id, ())) for turn in turns]

	# Turns after turn_id's position, oldest first, at most the newest `limit`.
	# An id that is None or not on this branch means from the start.
	def turns_after(self, session_id: str, turn_id: str | None, limit: int) -> list[Turn]:
		with self._lock:
			branch = self._branch(session_id, None)
			after = branches.position(self._conn, session_id, branch, turn_id) if turn_id else None
			return self._on_path(
				session_id, branch, "at > MAX(:after, (SELECT COUNT(*) FROM path) - :limit)", after=after or 0, limit=limit
			)

	# Turns at positions max(1, at - count + 1)..at, counted from 1 at the first turn, oldest first.
	def turns_upto(self, session_id: str, at: int, count: int, *, branch_id: str | None = None) -> list[Turn]:
		with self._lock:
			branch = self._branch(session_id, branch_id)
			return self._on_path(session_id, branch, "at > :last - :count AND at <= :last", last=at, count=count)

	# The ones on the active branch with these ids, oldest first.
	def turns_of(self, session_id: str, turn_ids: Collection[str]) -> list[Turn]:
		with self._lock:
			branch = self._branch(session_id, None)
			return self._on_path(session_id, branch, "id IN (SELECT value FROM json_each(:ids))", ids=json.dumps(list(turn_ids)))

	def turn_count(self, session_id: str, *, branch_id: str | None = None) -> int:
		with self._lock:
			return branches.revision(self._conn, session_id, self._branch(session_id, branch_id))

	# A turn's position, counted from 1 at the branch's first turn; None if it isn't there.
	def turn_position(self, session_id: str, turn_id: str) -> int | None:
		with self._lock:
			return branches.position(self._conn, session_id, self._branch(session_id, None), turn_id)

	def linked_actions(self, session_id: str) -> list[dict]:
		with self._lock:
			return pitches.linked(self._conn, session_id)

	# The provider references below are the active branch's.

	def seen_turn(self, session_id: str, provider: str) -> str | None:
		with self._lock:
			row = self._conn.execute(
				f"SELECT seen_turn_id FROM provider_refs WHERE {_REF}", (session_id, provider)
			).fetchone()
		return row[0] if row else None

	def native_ref(self, session_id: str, provider: str) -> str | None:
		with self._lock:
			row = self._conn.execute(
				f"SELECT native_ref FROM provider_refs WHERE {_REF}", (session_id, provider)
			).fetchone()
		return row[0] if row else None

	# None forgets the ref, and the last-seen marker with it.
	def set_native_ref(
		self, session_id: str, provider: str, ref: str | None, seen_turn_id: str | None = None
	) -> None:
		with self._lock:
			if ref is None:
				self._conn.execute(f"DELETE FROM provider_refs WHERE {_REF}", (session_id, provider))
			else:
				self._conn.execute(
					"""INSERT INTO provider_refs (session_id, branch_id, provider, native_ref, updated_at, seen_turn_id)
						VALUES (?, ?, ?, ?, ?, ?)
						ON CONFLICT (session_id, branch_id, provider) DO UPDATE SET native_ref = excluded.native_ref,
						updated_at = excluded.updated_at, seen_turn_id = excluded.seen_turn_id""",
					(session_id, branches.active(self._conn, session_id), provider, ref, time.time(), seen_turn_id),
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
