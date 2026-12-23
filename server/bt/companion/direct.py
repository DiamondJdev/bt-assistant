"""Turns the Mac runs itself: one provider, one end, nothing stored. Swift reports the outcome to Firefly."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing, nullcontext, suppress
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import Any

from bt.companion import temporary
from bt.companion.tools import parse_tools, turn_tools
from bt.config import PROVIDERS
from bt.llm import capabilities
from bt.llm.claude import ClaudeProvider
from bt.llm.codex import CodexProvider
from bt.llm.codex_login import CODEX_LOGIN
from bt.llm.codex_rpc import AppServerGone, RpcError
from bt.llm.handoff import HANDOFF_BYTES, READ_TOOL, Budget, budget, handoff_preamble
from bt.llm.provider import Conversation, Failure, Provider, ProviderEvent, Session, TextDelta, TurnEnd, TurnInput, TurnIO
from bt.llm.status import STATUS
from bt.personality.system_prompt import render_system_prompt, turn_note

log = logging.getLogger("bt.companion")

DRAIN_SECONDS = 5
Body = dict[str, Any]
Send = Callable[..., Awaitable[None]]
# What to do when a sign-in is rejected mid-turn. A refusal before the turn already says it.
SIGN_IN = {"claude": "Run `claude auth login` in Terminal.", "codex": "Sign in from BT's settings."}

_PROVIDERS: dict[str, Provider] = {}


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
	unseen: tuple[Any, ...]  # the turns before the message that the session hasn't read, as far as the ticket has them
	revision: int
	seen: int
	resume_ref: str | None
	model: str | None
	effort: str | None
	context: str | None
	tools: tuple[Body, ...]
	temporary: bool

	def preamble(self, limit_bytes: int | None) -> str | None:
		return handoff_preamble(
			self.unseen, first=self.seen == 0, start=self.revision - len(self.unseen),
			omitted=self.revision - 1 - self.seen - len(self.unseen),
			limit_bytes=HANDOFF_BYTES if limit_bytes is None else limit_bytes,
			reader=any(tool["function"]["name"] == READ_TOOL for tool in self.tools),
		)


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
	is_temporary = body.get("temporary", False)
	if type(is_temporary) is not bool:
		raise ValueError("temporary")
	outside = body.get("tools") or body.get("resume_ref") or body.get("context") or seen or revision != len(history)
	if is_temporary and outside:
		raise ValueError("temporary")  # it has only what was said in it
	# `revision` is the new message's position; the session has already read up to `seen`.
	unseen = tuple(SimpleNamespace(role=item["role"], text=item["text"]) for item in history[-(revision - seen):-1])
	return _Start(
		provider, session_id, history[-1]["text"], unseen, revision, seen,
		_optional(body, "resume_ref"), _optional(body, "model"), _optional(body, "effort"), _optional(body, "context"),
		parse_tools(body.get("tools", [])), is_temporary,
	)


def _failed(code: str, message: str | None = None, reset_at: float | None = None) -> Body:
	extra = {"message": message, "reset_at": reset_at}
	return {"status": "failed", "code": code} | {k: v for k, v in extra.items() if v is not None}


async def _model(name: str | None, effort: str | None, provider: Provider) -> Body:
	"""The model a turn would use, or a body with the `code` that says why it can't be sent."""
	status = await provider.status()
	if status.status == "error":
		return _failed("auth" if status.installed and not status.signed_in else "unavailable", status.message)
	if name is None and effort is None:
		return {"context": None}  # the CLI's own default, whatever that is
	found = await capabilities.models(provider, status)
	if found is None:
		return _failed("unavailable", "Could not check which models are available.")
	model = next((m for m in found if (m.id == name if name else m.default)), None)
	if model is None:
		return _failed("unsupported_model")
	if effort is not None and effort not in (model.efforts or ()):
		return _failed("unsupported_effort")
	return {"context": model.context}


def _budget(model: Body, text: str, note: str, tools: tuple[Body, ...]) -> Budget:
	return budget(model.get("context"), render_system_prompt(surface="text"), json.dumps(tools), text, note)


async def fit(body: Body) -> Body:
	"""Whether a message fits its model, asked before Firefly stores it. History doesn't count: it gives way."""
	try:
		text, model = _optional(body, "text"), _optional(body, "model")
		context, tools = _optional(body, "context"), parse_tools(body.get("tools", []))
		if text is None or body.get("provider") not in PROVIDERS:
			raise ValueError("text or provider")
	except ValueError:
		return {"code": "invalid"}
	found = await _model(model, None, provider_for(body["provider"]))
	if "code" in found:
		return {"code": found["code"]}
	room = _budget(found, text, turn_note(text, context=context), tools)
	return {"fits": room.fits, "needed": room.needed, "window": room.window}


async def _ready(start: _Start, provider: Provider) -> Body:
	"""`_model` for this turn. For a temporary one, also whether its CLI may run it."""
	if start.temporary:
		if start.provider not in temporary.TESTED:
			return _failed("temporary_unavailable", temporary.problem(start.provider, None))
		STATUS.invalidate(start.provider)  # the CLI may have been updated since the last check
	model = await _model(start.model, start.effort, provider)
	if start.temporary and "code" not in model:
		problem = temporary.problem(start.provider, (await provider.status()).version)
		return _failed("temporary_unavailable", problem) if problem else model
	return model


def _input(start: _Start, model: Body) -> TurnInput | None:
	"""What the provider is sent. None when a temporary chat doesn't fit: nothing could read what was left out."""
	if start.temporary:
		note, preamble = turn_note(start.text, memories=False), start.preamble(sys.maxsize)
		fits = _budget(model, start.text, f"{preamble}{note}", start.tools).fits
		return TurnInput(start.text, note, [], preamble) if fits else None
	note = turn_note(start.text, session_id=start.session_id, context=start.context)
	room = _budget(model, start.text, note, start.tools)
	return TurnInput(start.text, note, [], start.preamble(room.history_bytes))


async def start_turn(asked: Body, send: Send) -> Body:
	"""Run a start frame's turn and return its `ended` body."""
	try:
		start = _parse(asked["body"])
	except ValueError:
		return _failed("invalid")
	provider = provider_for(start.provider)
	model = await _ready(start, provider)
	if "code" in model:
		return model
	turn = _input(start, model)
	if turn is None:
		return _failed(
			"too_large", "This chat is too long for the model. Shorten your message, pick another model or start a new temporary chat.",
		)
	parts: list[str] = []
	end: ProviderEvent | None = None
	async with (
		temporary.private_folder() if start.temporary else nullcontext() as folder,
		turn_tools(asked["id"], start.tools, send, listen=start.provider == "codex") as tools,
	):
		conv = Conversation(
			start.session_id, None, tools.declared, model=start.model, effort=start.effort, tool_server=tools.server,
			private_dir=str(folder) if folder else None,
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
	if start.temporary:
		return ended | {"native_ref": None}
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


async def status(body: Body) -> Body:
	if body.get("provider") not in PROVIDERS:
		return {"code": "invalid"}
	provider = provider_for(body["provider"])
	# The owner pressed refresh: ask the CLI again, and let a turn find out whether a refused sign-in works now.
	refresh = body.get("refresh") is True
	if refresh:
		STATUS.clear_rejected(provider.key)
	said = await capabilities.answer(provider, refresh)
	version = said["provider"]["version"]
	# A CLI that is missing or broken already says so in its status.
	is_broken = version is None and said["provider"]["status"] == "error" and provider.key in temporary.TESTED
	return said | {"temporary": {"problem": None if is_broken else temporary.problem(provider.key, version)}}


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
