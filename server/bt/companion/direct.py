"""Turns the Mac runs itself: one provider, one end, nothing stored. Swift reports the outcome to Firefly."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing, nullcontext, suppress
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from bt.companion import temporary
from bt.companion.tools import parse_tools, turn_tools
from bt.config import PROVIDERS, get_config
from bt.llm import capabilities
from bt.llm.claude import ClaudeProvider
from bt.llm.codex import CodexProvider
from bt.llm.codex_login import CODEX_LOGIN
from bt.llm.codex_rpc import AppServerGone, RpcError
from bt.llm.file_access import files_note, parse_files
from bt.llm.files import message_text
from bt.llm.handoff import HANDOFF_BYTES, READ_TOOL, Budget, actions_note, budget, handoff_preamble
from bt.llm.provider import (
	Compacted,
	ContextUse,
	Conversation,
	Declined,
	Failure,
	File,
	FileAccess,
	FileStep,
	Provider,
	ProviderEvent,
	Reasoning,
	Session,
	TextDelta,
	TurnEnd,
	TurnInput,
	TurnIO,
)
from bt.llm.status import STATUS
from bt.personality.system_prompt import render_system_prompt, turn_note

log = logging.getLogger("bt.companion")

DRAIN_SECONDS = 5
CONTEXT_SECONDS = 2
ATTACHMENTS = "attachments"  # where the app keeps staged files, beside the folder it starts the companion in
MEDIA_TYPES = ("text/plain", "image/png", "image/jpeg", "image/gif", "image/webp")
# Anthropic refuses a request over 32 MB, and images grow by a third on the way.
ALL_IMAGES_BYTES = 22_000_000
COMPACT = "/compact"  # the Claude CLI's own command
COMPACT_SECONDS = 300.0  # nothing can be sent meanwhile, so a stalled one has to end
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


# Only for the meter, so a CLI that can't say or takes long doesn't hold up the reply.
async def _context(session: Session) -> ContextUse | None:
	try:
		async with asyncio.timeout(CONTEXT_SECONDS):
			return await session.context_used()
	# Stopping now changes nothing: the reply is complete.
	except (Exception, asyncio.CancelledError) as error:
		log.warning("context use unknown error_type=%s", type(error).__name__)
		return None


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
		context = await _context(session) if session and end.status == "completed" else None
		# A session that never answered may not exist on disk, so its reference is worth nothing.
		usable = session is not None and (output or end.status == "completed")
		yield replace(end, native_ref=session.native_ref if usable else None, context=context)
	finally:
		if session:
			if end is None:
				await _interrupt(session)
			await session.close()


@dataclass(frozen=True)
class _Staged:
	name: str
	media_type: str
	path: Path


def _staged(value: Any) -> tuple[_Staged, ...]:
	"""The files the app names. Raises ValueError for one outside the folder it stages them in."""
	if value == []:
		return ()
	folder = (Path(get_config().claude_cwd).parents[1] / ATTACHMENTS).resolve()
	files = []
	for item in value if isinstance(value, list) else [None]:
		name, kind, path = (item.get(k) for k in ("name", "media_type", "path")) if isinstance(item, dict) else (None,) * 3
		if not isinstance(name, str) or not name or kind not in MEDIA_TYPES or not isinstance(path, str):
			raise ValueError("attachments")
		if Path(path).resolve().parent != folder:
			raise ValueError("attachments")
		files.append(_Staged(name, kind, Path(path)))
	return tuple(files)


def _read(files: tuple[_Staged, ...]) -> tuple[File, ...]:
	return tuple(File(f.name, f.media_type, f.path.read_bytes()) for f in files)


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
	library: str | None  # Firefly's memories and skills for this message, as it words them
	tools: tuple[Body, ...]
	actions: str  # the outcomes on the ticket, as the model reads them
	files: tuple[_Staged, ...]
	temporary: bool
	access: FileAccess | None  # the folder it may work in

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


def _actions(body: Body) -> str:
	actions = body.get("actions", [])
	if not isinstance(actions, list) or not all(
		isinstance(a, dict) and isinstance(a.get("state"), str) and isinstance(a.get("summary"), str) for a in actions
	):
		raise ValueError("actions")
	return actions_note(actions)


def _with_actions(note: str, actions: str) -> str:
	return f"{note}\n\n{actions}" if actions else note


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
		names = item.get("attachments", [])
		if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
			raise ValueError("history")
	if history[-1]["role"] != "user" or not history[-1]["text"].strip():
		raise ValueError("history")
	is_temporary = body.get("temporary", False)
	if type(is_temporary) is not bool:
		raise ValueError("temporary")
	outside = any(body.get(name) for name in ("tools", "resume_ref", "context", "library", "actions", "attachments", "files"))
	if is_temporary and (outside or seen or revision != len(history)):
		raise ValueError("temporary")  # it has only what was said in it
	# `revision` is the new message's position; the session has already read up to `seen`.
	unseen = tuple(
		SimpleNamespace(role=item["role"], text=item["text"], attachments=[{"name": name} for name in item.get("attachments", [])])
		for item in history[-(revision - seen):-1]
	)
	return _Start(
		provider, session_id, history[-1]["text"], unseen, revision, seen,
		_optional(body, "resume_ref"), _optional(body, "model"), _optional(body, "effort"), _optional(body, "context"),
		_optional(body, "library"),
		parse_tools(body.get("tools", [])), _actions(body), _staged(body.get("attachments", [])), is_temporary,
		parse_files(body.get("files")),
	)


def _failed(code: str, message: str | None = None, reset_at: float | None = None) -> Body:
	extra = {"message": message, "reset_at": reset_at}
	return {"status": "failed", "code": code} | {k: v for k, v in extra.items() if v is not None}


async def _model(name: str | None, effort: str | None, provider: Provider, files: tuple[File, ...]) -> Body:
	"""The model a turn would use, or a body with the `code` that says why it can't be sent."""
	status = await provider.status()
	if status.status == "error":
		return _failed("auth" if status.installed and not status.signed_in else "unavailable", status.message)
	images = [f for f in files if f.is_image]
	if name is None and effort is None and not images:
		return {"context": None}  # the CLI's own default, whatever that is
	found = await capabilities.models(provider, status)
	if found is None:
		return _failed("unavailable", "Could not check which models are available.")
	model = next((m for m in found if (m.id == name if name else m.default)), None)
	if model is None:
		return _failed("unsupported_model")
	if effort is not None and effort not in (model.efforts or ()):
		return _failed("unsupported_effort")
	if images and (model.image_tokens is None or "image" not in (model.file_limits or {})):
		return _failed("unsupported_attachment")
	if images and (max(len(f.data) for f in images) > model.file_limits["image"] or sum(len(f.data) for f in images) > ALL_IMAGES_BYTES):
		return _failed("attachments_too_large")
	return {"context": model.context, "image_tokens": len(images) * (model.image_tokens or 0), "summaries": model.summaries}


# `turn` has no preamble yet: history gets what the rest leaves.
def _budget(model: Body, turn: TurnInput, tools: tuple[Body, ...]) -> Budget:
	return budget(
		model.get("context"), render_system_prompt(surface="text"), json.dumps(tools), message_text(turn),
		image_tokens=model.get("image_tokens", 0),
	)


async def fit(body: Body) -> Body:
	"""Whether a message fits its model, asked before Firefly stores it. History doesn't count: it gives way."""
	try:
		text, model = _optional(body, "text"), _optional(body, "model")
		context, tools = _optional(body, "context"), parse_tools(body.get("tools", []))
		actions = _actions(body)
		if text is None or body.get("provider") not in PROVIDERS:
			raise ValueError("text or provider")
		files = await asyncio.to_thread(_read, _staged(body.get("attachments", [])))
	except ValueError:
		return {"code": "invalid"}
	except OSError:
		return {"code": "attachment_missing"}
	found = await _model(model, None, provider_for(body["provider"]), files)
	if "code" in found:
		return {"code": found["code"]}
	room = _budget(found, TurnInput(text, _with_actions(turn_note(text, context=context), actions), [], files=files), tools)
	return {"fits": room.fits, "needed": room.needed, "window": room.window}


async def _ready(start: _Start, provider: Provider, files: tuple[File, ...]) -> Body:
	"""`_model` for this turn. For a temporary one, also whether its CLI may run it."""
	if start.temporary:
		if start.provider not in temporary.TESTED:
			return _failed("temporary_unavailable", temporary.problem(start.provider, None))
		STATUS.invalidate(start.provider)  # the CLI may have been updated since the last check
	model = await _model(start.model, start.effort, provider, files)
	if start.temporary and "code" not in model:
		problem = temporary.problem(start.provider, (await provider.status()).version)
		return _failed("temporary_unavailable", problem) if problem else model
	return model


def _input(start: _Start, model: Body, files: tuple[File, ...]) -> TurnInput | None:
	"""What the provider is sent. None when a temporary chat doesn't fit: nothing could read what was left out."""
	if start.temporary:
		turn = TurnInput(start.text, turn_note(start.text, memories=False), [], start.preamble(sys.maxsize))
		return turn if _budget(model, turn, start.tools).fits else None
	note = turn_note(start.text, session_id=start.session_id, context=start.context)
	note = _with_actions(f"{note} {start.library}" if start.library else note, start.actions)
	note = f"{note} {files_note(start.access)}" if start.access else note
	turn = TurnInput(start.text, note, [], files=files)
	return replace(turn, preamble=start.preamble(_budget(model, turn, start.tools).history_bytes))


async def start_turn(asked: Body, send: Send) -> Body:
	"""Run a start frame's turn and return its `ended` body."""
	try:
		start = _parse(asked["body"])
		files = await asyncio.to_thread(_read, start.files)
	except ValueError:
		return _failed("invalid")
	except OSError:
		return _failed("attachment_missing")
	provider = provider_for(start.provider)
	model = await _ready(start, provider, files)
	if "code" in model:
		return model
	turn = _input(start, model, files)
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
			summaries=model.get("summaries", False) and not start.temporary, private_dir=str(folder) if folder else None,
			files=start.access,
		)
		async with aclosing(stream_direct(provider, conv, turn, TurnIO(tools.call, ask=tools.ask if start.access else None), start.resume_ref)) as events:
			try:
				async for event in events:
					if isinstance(event, TextDelta):
						parts.append(event.chunk)
						await send("delta", asked["id"], text=event.chunk)
					elif activity := _activity(event):
						await send("activity", asked["id"], **activity)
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


# What the app can't see for itself. It runs BT's tools, so it already knows about those.
def _activity(event: ProviderEvent) -> Body | None:
	match event:
		case Reasoning(item, chunk):
			return {"step": "reasoning", "item": item, "text": chunk}
		case Declined(name):
			return {"step": "declined", "name": name}
		case FileStep(kind, worked, call):
			return {"step": "file", "kind": kind, "worked": worked, "call": call}
		case Compacted():
			return {"step": "compacted"}
	return None


def _context_body(end: TurnEnd) -> Body:
	return {"context": asdict(end.context)} if end.context else {}


def _ended(provider: str, end: TurnEnd, text: str) -> Body:
	kept = {"text": text, "native_ref": end.native_ref} | _context_body(end)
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


# -- compaction --


async def compact(body: Body) -> Body:
	"""Have a provider shorten its own session. The answer comes once it's done or has failed; Firefly's copy stays whole."""
	try:
		session_id, ref, model = (_optional(body, name) for name in ("session_id", "resume_ref", "model"))
		if session_id is None or ref is None or body.get("provider") not in PROVIDERS:
			raise ValueError("session_id, resume_ref or provider")
		access = parse_files(body.get("files"))  # Claude keeps its sessions by folder
	except ValueError:
		return {"code": "invalid"}
	provider = provider_for(body["provider"])
	found = await _model(model, None, provider, ())
	if "code" in found:
		return {"code": found["code"]}
	if (await capabilities.controls(provider, await provider.status())).compaction != "supported":
		return {"code": "unsupported"}
	done, end = False, None
	turn = TurnInput(COMPACT, "", [])
	try:
		async with asyncio.timeout(COMPACT_SECONDS):
			async with aclosing(stream_direct(provider, Conversation(session_id, None, model=model, files=access), turn, TurnIO(), ref)) as events:
				async for event in events:
					done = done or isinstance(event, Compacted)
					end = event
	except TimeoutError:
		return {"code": "timeout"}
	assert isinstance(end, TurnEnd)
	# A completed turn doesn't prove it; only the boundary says the session is shorter.
	if end.status != "completed" or not done or end.native_ref != ref:
		return {"code": end.failure.kind if end.failure else "failed"}
	return {"native_ref": ref} | _context_body(end)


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
