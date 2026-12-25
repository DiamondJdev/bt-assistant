"""Everything that waits for the owner's yes, for the clients that show one request at a time.

A turn that waits for its answer has a row in requests. An outside agent's call is a pitch of one action
(transcript/actions.py), shown here as a request too, so the browser and web chat can still answer it.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from contextlib import suppress
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import partial
from typing import Any, Literal

from bt.action_runner import AGENT_SESSION, ActionRunner, Operation, source_of, tool_operation
from bt.transcript import actions
from bt.transcript.actions import Action, Proposal, StaleActions
from bt.transcript.store import RequestRow, TranscriptStore, get_store

log = logging.getLogger("bt.approvals")

Decision = Literal["accept", "accept_for_session", "decline", "cancel"]
Listener = Callable[[str, RequestRow], None]

__all__ = ["AGENT_SESSION", "APPROVALS", "Answer", "Approvals", "Decision", "RequestRow"]


@dataclass(frozen=True)
class Answer:
	decision: Decision
	feedback: str | None


# An agent's call the way request clients know one. It has no conversation to allow it for.
def _call_row(action: Action, provider: str) -> RequestRow:
	status, decision = {
		"proposed": ("pending", None), "declined": ("resolved", "decline"),
	}.get(action.state, ("resolved", "accept"))
	return RequestRow(action.id, None, provider, action.kind, action.summary, status, decision, action.created_at)


class Approvals:
	def __init__(
		self, store: TranscriptStore | None = None, find: Callable[[str], Operation | None] = tool_operation,
		find_for_job: Callable[[str], Operation | None] = partial(tool_operation, by_agent=False),
	) -> None:
		self._store = store
		self.actions = ActionRunner(lambda: self.store, find, find_for_job)
		# The agent calls clients have been told about.
		self._shown: dict[str, RequestRow] = {}
		self._stop_watching: Callable[[], None] | None = None
		self._waiting: dict[str, tuple[asyncio.Future[Answer], str | None]] = {}
		self._granted: set[tuple[str, str]] = set()
		# Rows whose provider keeps its own "for this session" grants (remember=False).
		self._unremembered: set[str] = set()
		self._listeners: list[Listener] = []

	@property
	def store(self) -> TranscriptStore:
		return self._store or get_store()

	# Once per process, before anything is served: settles what the last one left, then runs what gets approved,
	# whichever client approves it.
	def start(self) -> None:
		self.expire_pending()
		actions.adopt_queued(self.store, source_of)
		self._shown = self._calls()
		self.actions.recover()
		loop = asyncio.get_running_loop()

		def moved() -> None:  # on whichever thread wrote
			with suppress(RuntimeError):  # the loop closed
				loop.call_soon_threadsafe(self._follow)

		self._stop_watching = self.store.listen(moved)
		self.actions.kick()

	async def stop(self) -> None:
		if self._stop_watching:
			self._stop_watching()
			self._stop_watching = None
		await self.actions.stop()

	# Tells clients which agent calls came and went, then runs whatever is approved.
	def _follow(self) -> None:
		before, self._shown = self._shown, self._calls()
		for row in [each for each in before.values() if each.id not in self._shown]:
			action = actions.get(self.store, row.id)
			# One that is gone was deleted with its conversation.
			gone = replace(row, status="cancelled", decision="cancel")
			self._notify("resolved", _call_row(action, row.provider) if action else gone)
		for row in [each for each in self._shown.values() if each.id not in before]:
			self._notify("request", row)
		self.actions.kick()

	def _calls(self) -> dict[str, RequestRow]:
		return {action.id: _call_row(action, provider) for action, provider in actions.waiting_calls(self.store)}

	# Waits, with no timeout, until a client answers or the turn ends. With remember=False the
	# session grant cache is neither read nor written; the caller keeps its own.
	async def ask(
		self, conversation_id: str | None, provider: str, kind: str, summary: str, *, remember: bool = True
	) -> Answer:
		if remember and conversation_id is not None and (conversation_id, kind) in self._granted:
			return Answer("accept", None)
		row = RequestRow(str(uuid.uuid4()), conversation_id, provider, kind, summary, "pending", None, time.time())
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
		source = await asyncio.to_thread(source_of, kind, arguments)
		call = Proposal(kind, arguments, summary, source_revision=source)
		await asyncio.to_thread(actions.propose_call, self.store, provider, call)
		self._follow()
		return RequestRow(call.id, None, provider, kind, summary, "pending", None, time.time())

	def answer(self, request_id: str, decision: Decision, feedback: str | None) -> bool:
		if actions.get(self.store, request_id):
			return self._answer_call(request_id, decision)
		row = self._settle(request_id, decision, feedback)
		if row is None:
			return False
		if decision == "accept_for_session" and row.conversation_id is not None and row.id not in self._unremembered:
			self._granted.add((row.conversation_id, row.kind))
		return True

	# These clients name no revision. A call waits only at its first one, and a changed call has a new id.
	def _answer_call(self, action_id: str, decision: Decision) -> bool:
		verdict: actions.Verdict = "approve" if decision in ("accept", "accept_for_session") else "decline"
		try:
			with self.store.transaction() as conn:
				actions.decide(conn, verdict, [(action_id, 1)])
		except StaleActions:
			return False
		self._follow()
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
		return sorted([*self.store.pending_requests(), *self._calls().values()], key=lambda row: row.created_at)

	def expire_pending(self) -> int:
		return self.store.expire_pending()

	def listen(self, fn: Listener) -> Callable[[], None]:
		self._listeners.append(fn)
		return lambda: self._listeners.remove(fn) if fn in self._listeners else None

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


APPROVALS = Approvals()
