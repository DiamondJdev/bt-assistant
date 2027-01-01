"""Runs one chat turn against a provider session."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from typing import Any

from bt.approvals import APPROVALS
from bt.config import get_config
from bt.llm import sessions
from bt.llm.handoff import HANDOFF_BYTES, Budget, actions_note, budget, handoff_preamble
from bt.llm.provider import (
	BothUnavailable,
	Compacted,
	Conversation,
	Declined,
	Failure,
	Fallback,
	FileStep,
	ProviderEvent,
	Reasoning,
	Session,
	TextDelta,
	ToolItem,
	TurnEnd,
	TurnFailed,
	TurnInput,
	TurnIO,
)
from bt.llm.status import STATUS
from bt.personality.system_prompt import recent_user_text, render_system_prompt, turn_note
from bt.tools.registry import specs
from bt.transcript.store import TranscriptStore, get_store


log = logging.getLogger("bt.llm.turns")

INTERRUPT_DRAIN_SECS = 5
# Failures that can mean a stale resume ref; limits and sign-in are not.
RETRY_KINDS = ("crashed", "other")
PREAMBLE_TURNS = 10_000
HISTORY_TURNS = 50
TOO_LARGE = "This message is too large: it needs about {needed:,} tokens and the model holds {window:,}. Send a shorter one."
SWITCHABLE = ("claude", "codex")
# Failures still there next turn move the conversation; a crash or empty reply falls back once.
STICKY_KINDS = ("usage_limit", "auth")
ASK = re.compile(r"^\s*ask\s+(claude|codex)\b[\s,:]", re.IGNORECASE)
# Conversations with a turn running: /mcp finds their client tools and call_client here.
LIVE: dict[str, tuple[Conversation, TurnIO]] = {}


@dataclass(frozen=True)
class TurnResult:
	text: str
	compute: str
	tools_used: tuple[str, ...]
	turn_id: str = ""  # the stored reply's id, set by answer_turn
	provider: str = ""  # the conversation's provider after this turn
	fallback_from: str | None = None  # the conversation's fallback note after this turn
	fell_back: Fallback | None = None  # this turn's fallback, if any
	steps: tuple[dict[str, Any], ...] = ()  # what it did besides writing, as stored with the reply
	final: str = ""  # the last thing it wrote, without what it said while it worked


# "Ask Codex …" / "ask Claude …" at the start of a message picks the provider for that turn only.
def ask_override(text: str) -> str | None:
	match = ASK.match(text)
	return match.group(1).lower() if match else None


# The provider for this turn, and whether a fallback from it moves the conversation.
def choose(stored: str | None, requested: str | None, text: str) -> tuple[str, bool]:
	cfg = get_config()
	if cfg.local:
		return "ollama", False
	base = requested or stored or cfg.provider
	override = ask_override(text)
	if override and override != base:
		return override, False
	return base, True


# The step an event adds to a reply's list, and the id of what it's about. It never says which file or command,
# or what the model thought. The Mac's own turns send the same (Runtime/SavedStep.swift).
def _step(event: ProviderEvent) -> tuple[str, dict[str, Any]] | None:
	def step(kind: str, name: str = "", worked: bool | None = None) -> dict[str, Any]:
		return {"kind": kind, "name": name, "worked": worked}

	match event:
		case ToolItem(name, worked, call):
			return call, step("tool", name, worked)
		case FileStep(kind, worked, call):
			return call, step("file", kind, worked)
		case Reasoning(item, _):
			return item, step("reasoning")
		case Declined(name):
			return "", step("declined", name)
		case Compacted():
			return "", step("compacted")
	return None


async def run_turn(
	session: Session,
	provider_key: str,
	turn: TurnInput,
	io: TurnIO,
	on_delta: Callable[[str], Awaitable[None]] | None,
) -> TurnResult:
	parts: list[TextDelta] = []
	steps: dict[str, dict[str, Any]] = {}  # by id, so a tool's result lands on its call
	acted = False  # used a tool, which a retry would repeat
	try:
		await session.start_turn(turn, io)
		async for event in session.events():
			if isinstance(event, TextDelta):
				parts.append(event)
				if on_delta:
					await on_delta(event.chunk)
			elif found := _step(event):
				steps[found[0] or f"#{len(steps)}"] = found[1]
				acted = acted or isinstance(event, ToolItem)
			elif isinstance(event, TurnEnd):
				if event.status == "failed":
					raise TurnFailed(event.failure or Failure("other", "failed", True), bool(parts or acted))
				if event.status == "interrupted":
					raise TurnFailed(Failure("other", "interrupted", True), bool(parts or acted))
				text = "".join(part.chunk for part in parts).strip()
				if not text:
					raise TurnFailed(Failure("other", "The model returned an empty reply.", True), acted)
				used = tuple(step["name"] for step in steps.values() if step["kind"] == "tool")
				last = next(part.item_id for part in reversed(parts) if part.chunk.strip())
				final = "".join(part.chunk for part in parts if part.item_id == last).strip()
				return TurnResult(text, provider_key, used, steps=tuple(steps.values()), final=final)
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
	raise TurnFailed(Failure("crashed", "events ended without a turn end", False), bool(parts or acted))


async def _drain_to_end(session: Session) -> None:
	async for event in session.events():
		if isinstance(event, TurnEnd):
			return


def _user_turns(history: list) -> int:
	return sum(1 for m in history if m.get("role") == "user")


# What a turn must carry, against what a model holds. A turn here doesn't name its model, so the window is the default one.
def _budget(conv: Conversation, text: str, note: str) -> Budget:
	tools = conv.client_tools + tuple({"name": s.name, "description": s.description, "parameters": s.properties} for s in specs())
	return budget(None, render_system_prompt(surface="text"), json.dumps(tools), text, note)


# Loads history, builds the turn note and stores the user turn, unless it is too large to send.
async def prepare_turn(
	session_id: str, text: str, context: str | None, *, store: TranscriptStore | None = None,
	conv: Conversation | None = None,
) -> TurnInput:
	store = store or get_store()
	earlier = await asyncio.to_thread(store.as_chat_messages, session_id, HISTORY_TURNS - 1)
	history = [*earlier, {"role": "user", "content": text}]
	# It reads every skill, and compares the message with every memory.
	note = await asyncio.to_thread(
		turn_note, recent_user_text(history), session_id=session_id, turns=_user_turns(history), context=context
	)
	done = actions_note(await asyncio.to_thread(store.linked_actions, session_id))
	note = f"{note}\n\n{done}" if done else note
	room = _budget(conv or Conversation(session_id, None), text, note)
	if not room.fits and not get_config().local:
		raise TurnFailed(Failure("too_large", TOO_LARGE.format(needed=room.needed, window=room.window), False))
	user = await asyncio.to_thread(store.add_turn, session_id, "user", text, input_mode="text", context=context)
	return TurnInput(text, note, history, turn_id=user.id, history_bytes=room.history_bytes)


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
	provider: str | None = None,
) -> TurnResult:
	store = store or get_store()
	cfg = get_config()
	if provider and not cfg.local:
		stored, _ = await asyncio.to_thread(store.conversation_provider, session_id)
		if provider != stored:
			await asyncio.to_thread(store.set_conversation_provider, session_id, provider, None)
	stored, _ = await asyncio.to_thread(store.conversation_provider, session_id)
	key, sticky = choose(stored, provider, text)
	turn = await prepare_turn(session_id, text, context, store=store, conv=conv)
	if io.telemetry:
		io.telemetry.history_turns = len(turn.history)
	manager = sessions.SESSIONS
	LIVE[session_id] = (conv, io)
	try:
		result, session, used, fell = await _with_fallback(store, conv, key, sticky, turn, io, on_delta)
		if io.telemetry:
			io.telemetry.provider = used
		reply = await asyncio.to_thread(store.add_turn, session_id, "bt", result.text, compute=used, steps=result.steps)
		await _save_ref(store, session_id, used, session.native_ref, reply.id)
		now, note = await asyncio.to_thread(store.conversation_provider, session_id)
		current = "ollama" if cfg.local else (now or cfg.provider)
		return replace(result, turn_id=reply.id, provider=current, fallback_from=note, fell_back=fell)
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


# Runs the turn on `key`; a failure before any output runs the same turn once on the other subscription.
async def _with_fallback(
	store: TranscriptStore,
	conv: Conversation,
	key: str,
	sticky: bool,
	turn: TurnInput,
	io: TurnIO,
	on_delta: Callable[[str], Awaitable[None]] | None,
) -> tuple[TurnResult, Session, str, Fallback | None]:
	sid = conv.session_id
	try:
		result, session = await _attempt(store, conv, key, turn, io, on_delta)
		return result, session, key, None
	except TurnFailed as exc:
		exc.provider = key
		owner_stopped = exc.failure.message == "interrupted"
		if key not in SWITCHABLE or exc.output or owner_stopped:
			raise
		first = exc.failure
	other = SWITCHABLE[1 - SWITCHABLE.index(key)]
	log.warning("provider failed before output, falling back error_type=%s", first.kind)
	# A request the failed provider left open must not outlive it.
	APPROVALS.cancel_for(sid)
	STATUS.invalidate(key)
	fell = Fallback(key, other, first)
	if io.telemetry:
		io.telemetry.fallbacks += 1
	if io.on_fallback:
		await io.on_fallback(fell)
	try:
		result, session = await _attempt(store, conv, other, turn, io, on_delta)
	except TurnFailed as exc:
		if exc.output:
			exc.provider = other
			raise
		raise BothUnavailable({key: first, other: exc.failure}) from exc
	if sticky and first.kind in STICKY_KINDS:
		await asyncio.to_thread(store.set_conversation_provider, sid, other, key)
	return result, session, other, fell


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
	session, resumed = await _open(conv, key, store)
	turn = replace(turn, preamble=await _handoff(store, sid, key, turn.history_bytes))
	streamed = False

	async def seen(chunk: str) -> None:
		nonlocal streamed
		streamed = True
		if on_delta:
			await on_delta(chunk)

	try:
		try:
			return await run_turn(session, key, turn, io, seen), session
		except TurnFailed as exc:
			# Only a just-resumed session that produced nothing can be a stale ref safe to replay.
			if not resumed or exc.output or exc.failure.kind not in RETRY_KINDS:
				raise
			log.warning("resumed session failed, retrying fresh error_type=%s", exc.failure.kind)
			await manager.discard(sid, forget_ref=True, store=store)
			session, _ = await _open(conv, key, store)
			turn = replace(turn, preamble=await _handoff(store, sid, key, turn.history_bytes))
			return await run_turn(session, key, turn, io, seen), session
	except TurnFailed as exc:
		# Output means the provider took the message; don't hand it the same message again.
		if exc.output:
			await _save_ref(store, sid, key, session.native_ref, turn.turn_id)
		raise
	except asyncio.CancelledError:
		if streamed:
			await _save_ref(store, sid, key, session.native_ref, turn.turn_id)
		raise


# A provider that cannot start (not installed, CLI gone) failed before any output.
async def _open(conv: Conversation, key: str, store: TranscriptStore) -> tuple[Session, bool]:
	try:
		session, _, resumed = await sessions.SESSIONS.acquire(conv, key, store=store)
	except Exception as exc:
		raise TurnFailed(Failure("crashed", type(exc).__name__, False), provider=key) from exc
	return session, resumed


async def _save_ref(store: TranscriptStore, session_id: str, key: str, ref: str | None, seen: str | None) -> None:
	if not ref:
		return
	try:
		if await asyncio.to_thread(sessions.SESSIONS.is_outdated, session_id, store):
			return
		await asyncio.to_thread(store.set_native_ref, session_id, key, ref, seen)
	except Exception as exc:
		# The reply is done; a lost ref only means the next turn starts fresh with recent history.
		log.warning("could not save the resume ref error_type=%s", type(exc).__name__)


# The turns this provider has not seen, before the new message. Ollama gets its history another way.
async def _handoff(
	store: TranscriptStore, session_id: str, key: str, limit_bytes: int = HANDOFF_BYTES
) -> str | None:
	if get_config().local:
		return None
	seen = await asyncio.to_thread(store.seen_turn, session_id, key)
	# The byte budget trims; the row limit only bounds the read.
	unseen = await asyncio.to_thread(store.turns_after, session_id, seen, PREAMBLE_TURNS)
	if len(unseen) < 2:
		return None
	start = await asyncio.to_thread(store.turn_position, session_id, unseen[0].id)
	return handoff_preamble(
		unseen[:-1], first=seen is None, start=start or 1, limit_bytes=limit_bytes, reader=get_config().tools_enabled
	)
