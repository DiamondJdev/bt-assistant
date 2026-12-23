"""Turns the Mac runs itself: one provider, one end, nothing stored. Swift reports the outcome to Firefly."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing, suppress
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import Any

from bt.companion.tools import parse_tools, turn_tools
from bt.config import PROVIDERS
from bt.llm.claude import ClaudeProvider
from bt.llm.codex import CodexProvider
from bt.llm.codex_login import CODEX_LOGIN
from bt.llm.codex_rpc import AppServerGone, RpcError
from bt.llm.handoff import handoff_preamble
from bt.llm.provider import Conversation, Failure, Provider, ProviderEvent, Session, TextDelta, TurnEnd, TurnInput, TurnIO
from bt.llm.status import STATUS, ProviderStatus
from bt.personality.system_prompt import turn_note

log = logging.getLogger("bt.companion")

DRAIN_SECONDS = 5
Body = dict[str, Any]
Send = Callable[..., Awaitable[None]]
# What to do when a sign-in is rejected mid-turn. A refusal before the turn already says it.
SIGN_IN = {"claude": "Run `claude auth login` in Terminal.", "codex": "Sign in from BT's settings."}

_PROVIDERS: dict[str, Provider] = {}
# What each CLI version and account last said it supports.
_CAPABILITIES: dict[tuple[str, str | None, str | None], Body] = {}


def provider_for(key: str) -> Provider:
	if key not in _PROVIDERS:
		_PROVIDERS[key] = ClaudeProvider() if key == "claude" else CodexProvider()
	return _PROVIDERS[key]


# -- one turn --


async def _interrupt(session: Session) -> None:
	with suppress(Exception):
		async with asyncio.timeout(DRAIN_SECONDS):
			await session.interrupt()
			async for event in session.events():
				if isinstance(event, TurnEnd):
					return


async def stream_direct(
	provider: Provider, conv: Conversation, turn: TurnInput, io: TurnIO, resume_ref: str | None
) -> AsyncIterator[ProviderEvent]:
	"""Run one turn on this provider only. The last event is always the one TurnEnd, even when cancelled."""
	session: Session | None = None
	end: TurnEnd | None = None
	output = False
	try:
		try:
			session = await provider.open_session(conv, resume_ref)
			await session.start_turn(turn, io)
			async for event in session.events():
				if isinstance(event, TurnEnd):
					end = event
					break
				output = True
				yield event
		except asyncio.CancelledError:
			if session:
				await _interrupt(session)
			end = TurnEnd("interrupted")
		except Exception as error:
			log.warning("direct turn failed provider=%s error_type=%s", provider.key, type(error).__name__)
			end = TurnEnd("failed", Failure("crashed", type(error).__name__, True))
		end = end or TurnEnd("failed", Failure("crashed", "StreamEnded", True))
		# A session that never answered may not exist on disk, so its reference is worth nothing.
		usable = session is not None and (output or end.status == "completed")
		yield replace(end, native_ref=session.native_ref if usable else None)
	finally:
		if session:
			if end is None:
				await _interrupt(session)
			await session.close()


@dataclass(frozen=True)
class _Start:
	provider: str
	session_id: str
	text: str
	preamble: str | None
	resume_ref: str | None
	model: str | None
	effort: str | None
	context: str | None
	tools: tuple[Body, ...]


def _optional(body: Body, name: str) -> str | None:
	value = body.get(name)
	if value is not None and (not isinstance(value, str) or not value):
		raise ValueError(name)
	return value


def _parse(body: Body) -> _Start:
	"""Reads a start frame: Firefly's ticket, plus the model and effort. Raises ValueError."""
	provider, session_id, history = body.get("provider"), _optional(body, "session_id"), body.get("history")
	revision, seen = body.get("revision"), body.get("seen_revision")
	if provider not in PROVIDERS or session_id is None:
		raise ValueError("provider or session_id")
	if type(revision) is not int or type(seen) is not int or not 0 <= seen < revision:
		raise ValueError("revision")
	if not isinstance(history, list) or not history:
		raise ValueError("history")
	for item in history:
		if not isinstance(item, dict) or item.get("role") not in ("user", "bt") or not isinstance(item.get("text"), str):
			raise ValueError("history")
	if history[-1]["role"] != "user" or not history[-1]["text"].strip():
		raise ValueError("history")
	# `revision` is the new message's position; the session has already read up to `seen`.
	unseen = [SimpleNamespace(**item) for item in history[-(revision - seen):-1]]
	preamble = handoff_preamble(unseen, first=seen == 0, start=revision - len(unseen), reader=False)
	return _Start(
		provider, session_id, history[-1]["text"], preamble,
		_optional(body, "resume_ref"), _optional(body, "model"), _optional(body, "effort"), _optional(body, "context"),
		parse_tools(body.get("tools", [])),
	)


def _failed(code: str, message: str | None = None, reset_at: float | None = None) -> Body:
	extra = {"message": message, "reset_at": reset_at}
	return {"status": "failed", "code": code} | {k: v for k, v in extra.items() if v is not None}


async def _refusal(asked: _Start, provider: Provider) -> Body | None:
	"""Why this turn can't be sent, found out before anything is."""
	status = await provider.status()
	if status.status == "error":
		return _failed("auth" if status.installed and not status.signed_in else "unavailable", status.message)
	if asked.model is None and asked.effort is None:
		return None
	found = await capabilities(provider, status)
	if found is None:
		return _failed("unavailable", "Could not check which models are available.")
	model = next((m for m in found["models"] if (m["id"] == asked.model if asked.model else m["default"])), None)
	if model is None:
		return _failed("unsupported_model")
	if asked.effort is not None and asked.effort not in model["efforts"]:
		return _failed("unsupported_effort")
	return None


async def start_turn(asked: Body, send: Send) -> Body:
	"""Run a start frame's turn and return its `ended` body."""
	try:
		start = _parse(asked["body"])
	except ValueError:
		return _failed("invalid")
	provider = provider_for(start.provider)
	if refusal := await _refusal(start, provider):
		return refusal
	note = turn_note(start.text, session_id=start.session_id, context=start.context)
	parts: list[str] = []
	end: ProviderEvent | None = None
	turn = TurnInput(start.text, note, [], start.preamble)
	async with turn_tools(asked["id"], start.tools, send, listen=start.provider == "codex") as tools:
		conv = Conversation(
			start.session_id, None, tools.declared, model=start.model, effort=start.effort, tool_server=tools.server,
		)
		async with aclosing(stream_direct(provider, conv, turn, TurnIO(tools.call), start.resume_ref)) as events:
			try:
				async for event in events:
					if isinstance(event, TextDelta):
						parts.append(event.chunk)
						await send("delta", asked["id"], text=event.chunk)
					elif isinstance(event, TurnEnd):
						tools.close()
						end = event
			except asyncio.CancelledError:
				# Cancelled while sending: hand it to the stream, which stops the provider and gives the end.
				tools.close()
				end = end or await events.athrow(asyncio.CancelledError())
	assert isinstance(end, TurnEnd)
	ended = _ended(start.provider, end, "".join(parts).strip())
	# Firefly offers the same reference again, so the app has to know to start the next turn without it.
	if start.resume_ref and ended.get("code") == "crashed" and end.native_ref is None:
		return ended | {"code": "resume_failed"}
	return ended


def _ended(provider: str, end: TurnEnd, text: str) -> Body:
	kept = {"text": text, "native_ref": end.native_ref}
	if end.status == "completed" and not text:
		return _failed("empty", "The model returned an empty reply.") | kept
	if end.status != "failed":
		return {"status": end.status} | kept
	failure = end.failure or Failure("other", "failed", True)
	message: str | None = failure.message
	if failure.kind == "crashed":
		message = None  # an exception's name, which tells the owner nothing
	elif failure.kind == "auth":
		message = f"{message} {SIGN_IN[provider]}"
	return _failed(failure.kind, message, failure.reset_at) | kept


# -- status and sign-in --


async def capabilities(provider: Provider, status: ProviderStatus) -> Body | None:
	key = (provider.key, status.version, status.account_label)
	if key not in _CAPABILITIES:
		try:
			models = await provider.models()
		except Exception as error:
			log.warning("model list failed provider=%s error_type=%s", provider.key, type(error).__name__)
			return None
		# Neither CLI reports a window or what is left without a turn, so both stay unknown.
		_CAPABILITIES[key] = {"provider": provider.key, "version": status.version, "models": models, "usage": None}
	return _CAPABILITIES[key]


async def status(body: Body) -> Body:
	if body.get("provider") not in PROVIDERS:
		return {"code": "invalid"}
	provider = provider_for(body["provider"])
	# The owner pressed refresh: ask the CLI again, and let a turn find out whether a refused sign-in works now.
	if body.get("refresh") is True:
		STATUS.clear_rejected(provider.key)
	found = await provider.status()
	return {"provider": found.wire(), "capabilities": await capabilities(provider, found) if found.signed_in else None}


# Claude has no sign-in here: it uses the owner's own `claude auth login`.
async def auth(body: Body) -> Body:
	if body.get("provider") != "codex":
		return {"code": "unsupported"}
	try:
		match body.get("action"):
			case "start":
				state = await CODEX_LOGIN.start()
			case "poll":
				state = CODEX_LOGIN.current()
			case "cancel":
				state = await CODEX_LOGIN.cancel()
			case _:
				return {"code": "invalid"}
	except (AppServerGone, RpcError, KeyError) as error:
		log.warning("codex sign-in failed error_type=%s", type(error).__name__)
		return {"code": "unavailable"}
	return state.wire() if state else {"code": "not_started"}
