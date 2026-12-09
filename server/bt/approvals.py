"""Approval requests saved as rows, so they survive a dropped socket and any client can answer them."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from contextlib import suppress
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from bt.transcript.store import RequestRow, TranscriptStore, get_store

log = logging.getLogger("bt.approvals")

Decision = Literal["accept", "accept_for_session", "decline", "cancel"]
Listener = Callable[[str, RequestRow], None]
Runner = Callable[[RequestRow], Awaitable[None]]
AGENT_SESSION = "mcp-agent"

__all__ = ["APPROVALS", "Answer", "Approvals", "Decision", "RequestRow"]


@dataclass(frozen=True)
class Answer:
	decision: Decision
	feedback: str | None


# Runs a queued agent call with its saved arguments. The result goes nowhere: the agent has moved on.
async def run_queued(row: RequestRow) -> None:
	from bt.tools.registry import _REGISTRY, default_context, load_builtins, run_tool

	# After a restart nothing else may have loaded the registry yet.
	load_builtins()
	spec = _REGISTRY.get(row.kind)
	if spec is None or row.arguments is None:
		log.warning("queued request has no tool id=%s", row.id)
		return
	await run_tool(spec, default_context(AGENT_SESSION, "text"), json.loads(row.arguments))


class Approvals:
	def __init__(self, store: TranscriptStore | None = None, runner: Runner = run_queued):
		self._store = store
		self._runner = runner
		self._waiting: dict[str, tuple[asyncio.Future[Answer], str | None]] = {}
		self._granted: set[tuple[str, str]] = set()
		# Rows whose provider keeps its own "for this session" grants (remember=False).
		self._unremembered: set[str] = set()
		self._listeners: list[Listener] = []
		self._running: set[asyncio.Task] = set()

	@property
	def store(self) -> TranscriptStore:
		return self._store or get_store()

	# Waits, with no timeout, until a client answers or the turn ends. With remember=False the
	# session grant cache is neither read nor written; the caller keeps its own.
	async def ask(
		self, conversation_id: str | None, provider: str, kind: str, summary: str, *, remember: bool = True
	) -> Answer:
		if remember and conversation_id is not None and (conversation_id, kind) in self._granted:
			return Answer("accept", None)
		row = self._row(conversation_id, provider, kind, summary, None)
		future: asyncio.Future[Answer] = asyncio.get_running_loop().create_future()
		self._waiting[row.id] = (future, conversation_id)
		if not remember:
			self._unremembered.add(row.id)
		# The insert runs to the end even if the turn is cancelled, so the cancel settles a written row.
		insert = asyncio.ensure_future(asyncio.to_thread(self.store.add_request, row))
		try:
			await asyncio.shield(insert)
			self._notify("request", row)
			return await future
		except asyncio.CancelledError:
			with suppress(Exception):
				await insert
			self._settle(row.id, "cancel", None)
			raise
		finally:
			self._waiting.pop(row.id, None)
			self._unremembered.discard(row.id)

	# Saves an agent call to run on accept and returns at once.
	async def queue(self, provider: str, kind: str, summary: str, arguments: dict[str, Any]) -> RequestRow:
		row = self._row(None, provider, kind, summary, json.dumps(arguments, sort_keys=True))
		await asyncio.to_thread(self.store.add_request, row)
		self._notify("request", row)
		return row

	def answer(self, request_id: str, decision: Decision, feedback: str | None) -> bool:
		row = self._settle(request_id, decision, feedback)
		if row is None:
			return False
		if decision == "accept_for_session" and row.conversation_id is not None and row.id not in self._unremembered:
			self._granted.add((row.conversation_id, row.kind))
		if row.arguments is not None and decision in ("accept", "accept_for_session"):
			task = asyncio.get_running_loop().create_task(self._run(row))
			self._running.add(task)
			task.add_done_callback(self._running.discard)
		return True

	def cancel_for(self, conversation_id: str) -> int:
		ids = [rid for rid, (_, cid) in self._waiting.items() if cid == conversation_id]
		return sum(1 for rid in ids if self._settle(rid, "cancel", None))

	def decline_for(self, conversation_id: str, feedback: str) -> bool:
		for rid, (_, cid) in list(self._waiting.items()):
			if cid == conversation_id:
				return self.answer(rid, "decline", feedback)
		return False

	def forget_session(self, conversation_id: str) -> None:
		self._granted = {g for g in self._granted if g[0] != conversation_id}

	def pending(self) -> list[RequestRow]:
		return self.store.pending_requests()

	def expire_pending(self) -> int:
		return self.store.expire_pending()

	def listen(self, fn: Listener) -> Callable[[], None]:
		self._listeners.append(fn)
		return lambda: self._listeners.remove(fn) if fn in self._listeners else None

	def _row(self, conversation_id, provider, kind, summary, arguments) -> RequestRow:
		return RequestRow(str(uuid.uuid4()), conversation_id, provider, kind, summary, "pending", None, time.time(), arguments)

	def _settle(self, request_id: str, decision: Decision, feedback: str | None) -> RequestRow | None:
		status = "cancelled" if decision == "cancel" else "resolved"
		row = self.store.settle_request(request_id, status, decision)
		if row is None:
			return None
		waiting = self._waiting.get(request_id)
		if waiting and not waiting[0].done():
			waiting[0].set_result(Answer(decision, feedback))
		self._notify("resolved", row)
		return row

	def _notify(self, event: str, row: RequestRow) -> None:
		for fn in list(self._listeners):
			try:
				fn(event, row)
			except Exception as exc:
				log.warning("approval listener failed error_type=%s", type(exc).__name__)

	async def _run(self, row: RequestRow) -> None:
		try:
			await self._runner(row)
		except Exception as exc:
			log.warning("queued request failed id=%s error_type=%s", row.id, type(exc).__name__)


APPROVALS = Approvals()
