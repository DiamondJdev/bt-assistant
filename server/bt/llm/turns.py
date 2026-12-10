"""Runs one chat turn against a provider session."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, replace

from bt.approvals import APPROVALS
from bt.config import get_config
from bt.llm import sessions
from bt.llm.handoff import handoff_preamble
from bt.llm.provider import Conversation, Failure, Session, TextDelta, ToolItem, TurnEnd, TurnFailed, TurnInput, TurnIO
from bt.personality.system_prompt import recent_user_text, turn_note
from bt.transcript.store import TranscriptStore, get_store


log = logging.getLogger("bt.llm.turns")

INTERRUPT_DRAIN_SECS = 5
# Failures that can mean a stale resume ref; limits and sign-in are not.
RETRY_KINDS = ("crashed", "other")
PREAMBLE_TURNS = 10_000
# Conversations with a turn running: /mcp finds their client tools and call_client here.
LIVE: dict[str, tuple[Conversation, TurnIO]] = {}


@dataclass(frozen=True)
class TurnResult:
	text: str
	compute: str
	tools_used: tuple[str, ...]
	turn_id: str = ""  # the stored reply's id, set by answer_turn


async def run_turn(
	session: Session,
	provider_key: str,
	turn: TurnInput,
	io: TurnIO,
	on_delta: Callable[[str], Awaitable[None]] | None,
) -> TurnResult:
	parts: list[str] = []
	tools: list[str] = []
	try:
		await session.start_turn(turn, io)
		async for event in session.events():
			if isinstance(event, TextDelta):
				parts.append(event.chunk)
				if on_delta:
					await on_delta(event.chunk)
			elif isinstance(event, ToolItem):
				tools.append(event.name)
			elif isinstance(event, TurnEnd):
				if event.status == "failed":
					raise TurnFailed(event.failure or Failure("other", "failed", True), bool(parts or tools))
				if event.status == "interrupted":
					raise TurnFailed(Failure("other", "interrupted", True), bool(parts or tools))
				text = "".join(parts).strip()
				if not text:
					raise TurnFailed(Failure("other", "The model returned an empty reply.", True), bool(tools))
				return TurnResult(text, provider_key, tuple(tools))
	except TurnFailed:
		raise
	except Exception:
		# A failed delivery (say a dropped socket) leaves the provider mid-turn; stop it.
		with suppress(Exception):
			await session.interrupt()
		raise
	except asyncio.CancelledError:
		# Leave no stale TurnEnd behind for the session's next turn.
		with suppress(Exception):
			await session.interrupt()
			await asyncio.wait_for(_drain_to_end(session), INTERRUPT_DRAIN_SECS)
		raise
	raise TurnFailed(Failure("crashed", "events ended without a turn end", False), bool(parts or tools))


async def _drain_to_end(session: Session) -> None:
	async for event in session.events():
		if isinstance(event, TurnEnd):
			return


def _user_turns(history: list) -> int:
	return sum(1 for m in history if m.get("role") == "user")


# Stores the user turn, loads history and builds the turn note.
async def prepare_turn(
	session_id: str, text: str, context: str | None, *, store: TranscriptStore | None = None
) -> TurnInput:
	store = store or get_store()
	user = await asyncio.to_thread(store.add_turn, session_id, "user", text, input_mode="text", context=context)
	history = await asyncio.to_thread(store.as_chat_messages, session_id)
	note = turn_note(recent_user_text(history), session_id=session_id, turns=_user_turns(history), context=context)
	return TurnInput(text, note, history, turn_id=user.id)


# Answers through the conversation's live session, stores the reply and moves the provider's marker.
async def answer_turn(
	session_id: str,
	text: str,
	context: str | None,
	conv: Conversation,
	io: TurnIO,
	on_delta: Callable[[str], Awaitable[None]] | None,
	*,
	store: TranscriptStore | None = None,
) -> TurnResult:
	store = store or get_store()
	turn = await prepare_turn(session_id, text, context, store=store)
	if io.telemetry:
		io.telemetry.history_turns = len(turn.history)
	key = get_config().active_provider
	manager = sessions.SESSIONS
	LIVE[session_id] = (conv, io)
	try:
		result, session = await _attempt(store, conv, key, turn, io, on_delta)
		reply = await asyncio.to_thread(store.add_turn, session_id, "bt", result.text, compute=key)
		await _save_ref(store, session_id, key, session.native_ref, reply.id)
		return replace(result, turn_id=reply.id)
	except TurnFailed:
		raise
	except (Exception, asyncio.CancelledError):
		# The interrupted session may be out of step; the next turn resumes by ref.
		await manager.discard(session_id, forget_ref=False, store=store)
		raise
	finally:
		# Every way a turn ends settles its pending approvals; a failure here must not keep the lease.
		try:
			APPROVALS.cancel_for(session_id)
		except Exception as exc:
			log.warning("cancelling requests failed error_type=%s", type(exc).__name__)
		LIVE.pop(session_id, None)
		manager.release(session_id)


# One provider's try, retrying once fresh when a just-resumed session fails before any output.
async def _attempt(
	store: TranscriptStore,
	conv: Conversation,
	key: str,
	turn: TurnInput,
	io: TurnIO,
	on_delta: Callable[[str], Awaitable[None]] | None,
) -> tuple[TurnResult, Session]:
	sid = conv.session_id
	manager = sessions.SESSIONS
	session, _, resumed = await manager.acquire(conv, key, store=store)
	turn = replace(turn, preamble=await _handoff(store, sid, key))
	try:
		try:
			return await run_turn(session, key, turn, io, on_delta), session
		except TurnFailed as exc:
			# Only a just-resumed session that produced nothing can be a stale ref safe to replay.
			if not resumed or exc.output or exc.failure.kind not in RETRY_KINDS:
				raise
			log.warning("resumed session failed, retrying fresh error_type=%s", exc.failure.kind)
			await manager.discard(sid, forget_ref=True, store=store)
			session, _, _ = await manager.acquire(conv, key, store=store)
			turn = replace(turn, preamble=await _handoff(store, sid, key))
			return await run_turn(session, key, turn, io, on_delta), session
	except TurnFailed as exc:
		# Output means the provider took the message; don't hand it the same message again.
		if exc.output:
			await _save_ref(store, sid, key, session.native_ref, turn.turn_id)
		raise


async def _save_ref(store: TranscriptStore, session_id: str, key: str, ref: str | None, seen: str | None) -> None:
	if not ref:
		return
	try:
		await asyncio.to_thread(store.set_native_ref, session_id, key, ref, seen)
	except Exception as exc:
		# The reply is done; a lost ref only means the next turn starts fresh with recent history.
		log.warning("could not save the resume ref error_type=%s", type(exc).__name__)


# The turns this provider has not seen, before the new message. Ollama gets its history another way.
async def _handoff(store: TranscriptStore, session_id: str, key: str) -> str | None:
	if get_config().local:
		return None
	seen = await asyncio.to_thread(store.seen_turn, session_id, key)
	# The byte budget trims; the row limit only bounds the read.
	unseen = await asyncio.to_thread(store.turns_after, session_id, seen, PREAMBLE_TURNS)
	return handoff_preamble(unseen[:-1], first=seen is None)
