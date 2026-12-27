"""Keeps one live provider session per conversation and closes it when idle."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import dataclass

from bt.llm.claude import ClaudeProvider
from bt.llm.codex import CodexProvider
from bt.llm.ollama import OllamaProvider
from bt.approvals import APPROVALS
from bt.library import get_memory
from bt.llm.provider import Conversation, Provider, Session
from bt.llm.tokens import TOKENS
from bt.transcript import memory_edits
from bt.transcript.store import TranscriptStore, get_store

log = logging.getLogger("bt.llm.sessions")


@dataclass
class _Live:
	session: Session
	provider: str
	tools: frozenset[str]
	branch: str
	memories: frozenset[tuple[str, str]]  # what its system prompt says BT remembers
	edits: int | None  # the owner's memory edits before it opened; None if one was still waiting for its file
	idle: asyncio.TimerHandle | None = None


def _tool_names(conv: Conversation) -> frozenset[str]:
	return frozenset(t["function"]["name"] for t in conv.client_tools)


def _memory_titles() -> frozenset[tuple[str, str]]:
	try:
		return frozenset((m.name, m.description) for m in get_memory().index())
	except OSError:
		return frozenset()


# Turns in one conversation never overlap (the transcript lease), so no lock is needed.
class SessionManager:
	def __init__(self, providers: Mapping[str, Provider], idle_secs: float = 120.0):
		self._providers = providers
		self._idle_secs = idle_secs
		self._live: dict[str, _Live] = {}
		# Idle closes still running, by conversation: a reopen waits for its own, so a resume
		# never races the old session's unsubscribe.
		self._closing: dict[str, asyncio.Task] = {}

	def provider(self, key: str) -> Provider:
		return self._providers[key]

	# Returns the session, whether it was just opened without a resume ref (fresh),
	# and whether it was just opened with one (resumed). A reused session is neither.
	async def acquire(
		self, conv: Conversation, provider_key: str, *, store: TranscriptStore | None = None
	) -> tuple[Session, bool, bool]:
		sid = conv.session_id
		closing = self._closing.get(sid)
		if closing is not None:
			await asyncio.gather(closing, return_exceptions=True)
		live = self._live.get(sid)
		if live and live.idle:
			live.idle.cancel()
			live.idle = None
		store = store or get_store()
		branch = await asyncio.to_thread(store.active_branch, sid)
		wanted = (provider_key, _tool_names(conv), branch)
		memories = await asyncio.to_thread(_memory_titles)
		edits = await asyncio.to_thread(memory_edits.count, store)
		if edits is None:
			# Try again, or every turn opens a new session until BT restarts. `edits` stays None: this turn's
			# note may already have the old words.
			await asyncio.to_thread(memory_edits.recover, store)
		if live:
			outdated = edits is None or live.edits != edits
			same = (live.provider, live.tools, live.branch) == wanted
			# A corrected or deleted memory must not stay in the prompt. A new one can wait: turns search for it.
			if same and not outdated and live.memories <= memories and not getattr(live.session, "dead", False):
				return live.session, False, False
		try:
			if live:
				# Same conversation with another provider, toolset, branch or prompt: keep its /mcp token and chat grants.
				self._live.pop(sid, None)
				await _close(live.session)
				if outdated:  # its own history still has the old words
					await asyncio.to_thread(store.set_native_ref, sid, live.provider, None)
			ref = await asyncio.to_thread(store.native_ref, sid, provider_key)
			session, ref = await self._open(conv, provider_key, ref, store)
		except BaseException:  # a cancelled turn too
			_forget(sid)
			raise
		self._live[sid] = _Live(session, *wanted, memories, edits)
		return session, ref is None, ref is not None

	# Returns the ref it resumed from, too: None if it had to start fresh.
	async def _open(self, conv: Conversation, provider_key: str, ref: str | None, store: TranscriptStore) -> tuple[Session, str | None]:
		provider = self._providers[provider_key]
		try:
			return await provider.open_session(conv, ref), ref
		except Exception as exc:
			if ref is None:
				raise
			# A stale ref can stop the CLI during connect; drop it and start fresh once.
			log.warning("resume failed to open, starting fresh error_type=%s", type(exc).__name__)
			await asyncio.to_thread(store.set_native_ref, conv.session_id, provider_key, None)
			return await provider.open_session(conv, None), None

	# Whether the owner has edited a memory since this session opened, or an edit is waiting. It must not be resumed then.
	def is_outdated(self, session_id: str, store: TranscriptStore) -> bool:
		live = self._live.get(session_id)
		if live is None:
			return False
		edits = memory_edits.count(store)
		return edits is None or live.edits != edits

	def release(self, session_id: str) -> None:
		live = self._live.get(session_id)
		if live is None:
			return
		if live.idle:
			live.idle.cancel()
		live.idle = asyncio.get_running_loop().call_later(self._idle_secs, self._close_idle, session_id)

	def _close_idle(self, session_id: str) -> None:
		live = self._live.pop(session_id, None)
		if live is None:
			return
		_forget(session_id)
		task = asyncio.create_task(_close(live.session))
		self._closing[session_id] = task
		task.add_done_callback(lambda t: self._closing.pop(session_id, None) if self._closing.get(session_id) is t else None)

	async def discard(self, session_id: str, *, forget_ref: bool, store: TranscriptStore | None = None) -> None:
		live = self._live.pop(session_id, None)
		if live:
			_forget(session_id)
			if live.idle:
				live.idle.cancel()
			await _close(live.session)
		if forget_ref and live:
			await asyncio.to_thread((store or get_store()).set_native_ref, session_id, live.provider, None)

	async def close_all(self) -> None:
		# At once: each can take seconds, and the server has only so long to stop.
		await asyncio.gather(*(self.discard(sid, forget_ref=False) for sid in list(self._live)))
		await asyncio.gather(*self._closing.values(), return_exceptions=True)


# A closed session's /mcp token and "allow for this chat" grants end with it.
def _forget(session_id: str) -> None:
	TOKENS.revoke(session_id)
	APPROVALS.forget_session(session_id)


async def _close(session: Session) -> None:
	try:
		await session.close()
	except Exception as exc:
		log.warning("session close failed error_type=%s", type(exc).__name__)


SESSIONS = SessionManager({"claude": ClaudeProvider(), "codex": CodexProvider(), "ollama": OllamaProvider()})
