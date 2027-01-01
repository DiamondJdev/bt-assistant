"""/runtime/v1/ws: how the Mac app reserves a turn it runs itself and hands back the result.

Replies come in the order of the requests. Once the app has synced, new changes also arrive on their own,
marked live. Closing the socket leaves an open turn open. tests/fixtures/direct/v2.json shows every frame.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import ExitStack, suppress
from dataclasses import asdict
from typing import Annotated, Any, Literal, get_args

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator

from bt.config import get_config
from bt.gateway.chat_ws import FAILED, UNRECOGNIZED, ChatText, ProviderKey
from bt.gateway.stopping import stop_work
from bt.job_runner import JOBS
from bt.llm import claude_models
from bt.llm.handoff import READ_MAX_COUNT, read_conversation
from bt.personality.system_prompt import RECALL_TURNS, library_note
from bt.tools.registry import ToolFailure, default_context, dispatch_call
from bt.transcript import changes
from bt.transcript.attachments import MAX_PER_TURN
from bt.transcript.actions import StaleActions
from bt.transcript.commands import Commands, DeleteConversation
from bt.transcript.direct import DirectError, DirectTurns, Fork, Ticket
from bt.transcript.store import TranscriptStore, get_store

log = logging.getLogger("bt.gateway")
router = APIRouter()

VERSION = 2
MAX_REPLY_CHARS = 1_000_000
# The app shortens to these too (Runtime/SavedStep.swift): a refused step would hold up the reply.
MAX_STEPS = 500
MAX_STEP_NAME_CHARS = 128
# JSON takes at most six bytes a character, which makes a step 1 KB; the rest of a frame is short. bt/main.py gives uvicorn this limit.
MAX_FRAME_BYTES = MAX_REPLY_CHARS * 6 + MAX_STEPS * 1_024 + 4_096

# With every message, whose size the app checked before this was known. The reply's reserve leaves room for it.
MAX_LIBRARY_CHARS = 12_000

Id = Annotated[str, Field(min_length=1, max_length=128)]
Revision = Annotated[int, Field(ge=0)]


class _Frame(BaseModel):
	# An unknown field is refused: ignoring one could store a message somewhere the app didn't mean.
	model_config = ConfigDict(strict=True, extra="forbid")
	v: int = Field(ge=VERSION, le=VERSION)  # a Literal would accept true


# BT has no login: profile_id names an installed app, and its turns are kept apart from other apps'.
class Hello(_Frame):
	type: Literal["hello"]
	profile_id: Id


class ForkFrom(BaseModel):
	model_config = ConfigDict(strict=True, extra="forbid")
	turn_id: Id | None  # null replaces the first message


class Begin(_Frame):
	type: Literal["begin"]
	session_id: str = Field(max_length=128)  # empty starts a conversation
	branch_id: Id
	request_id: Id
	revision: Revision
	provider: ProviderKey
	text: ChatText
	attachment_ids: Annotated[list[Id], Field(max_length=MAX_PER_TURN)] = []  # uploaded first (gateway/attachments.py)
	fork: ForkFrom | None = None  # send as a new branch, in place of the message after this turn


# Something BT did for a reply. A kind this server doesn't know is kept; the app that reads it decides.
class Step(BaseModel):
	model_config = ConfigDict(strict=True, extra="forbid")
	kind: str = Field(min_length=1, max_length=32)
	name: str = Field(default="", max_length=MAX_STEP_NAME_CHARS)
	worked: bool | None = None


class Finish(_Frame):
	type: Literal["finish"]
	turn_id: Id
	revision: Revision
	status: Literal["completed", "failed", "interrupted"]
	text: str = Field(max_length=MAX_REPLY_CHARS)
	native_ref: Id | None
	steps: Annotated[list[Step], Field(max_length=MAX_STEPS)] = []


class Cancel(_Frame):
	type: Literal["cancel"]
	turn_id: Id


class StatusOf(_Frame):
	type: Literal["status"]
	request_id: Id | None = None
	session_id: Id | None = None
	branch_id: Id | None = None  # with session_id; the active branch if left out

	@model_validator(mode="after")
	def _one_subject(self) -> StatusOf:
		if (self.request_id is None) == (self.session_id is None):
			raise ValueError("Ask about a request or a conversation")
		if self.branch_id is not None and self.session_id is None:
			raise ValueError("A branch needs its conversation")
		return self


# Earlier messages for the model, while its turn runs. Only from that turn's branch.
class Read(_Frame):
	type: Literal["read"]
	turn_id: Id
	at: Annotated[int, Field(ge=1)]
	count: Annotated[int, Field(ge=1, le=READ_MAX_COUNT)]
	text_offset: Annotated[int, Field(ge=0)] = 0


# A memory, a skill or the list of schedules for the model, while its turn runs. Only what reads; a change is a command.
class Library(_Frame):
	type: Literal["library"]
	turn_id: Id
	tool: Literal["load_skill", "memory_read", "memory_search", "list_schedules"]
	args: dict[str, Any]


class RunCommand(_Frame):
	type: Literal["command"]
	request_id: Id
	name: Id
	args: dict[str, Any]


class CommandStatus(_Frame):
	type: Literal["command_status"]
	request_id: Id


class Sync(_Frame):
	type: Literal["sync"]
	epoch: str = Field(max_length=128)  # empty the first time
	after: Annotated[int, Field(ge=0)]


Request = TypeAdapter(
	Annotated[Begin | Finish | Cancel | StatusOf | Read | Library | RunCommand | CommandStatus, Field(discriminator="type")]
)


def _frame(kind: str, **fields: Any) -> dict[str, Any]:
	return {"v": VERSION, "type": kind, **fields}


def _error(code: str, message: str, asked: dict[str, Any], revision: int | None = None) -> dict[str, Any]:
	ids = {key: asked[key] if isinstance(asked.get(key), str) else None for key in ("request_id", "turn_id")}
	return _frame("error", code=code, message=message, **ids, revision=revision)


def _parse(raw: str | None) -> dict[str, Any]:
	try:
		value = json.loads(raw or "")
	except ValueError:
		return {}
	return value if isinstance(value, dict) else {}


def _answer(store: TranscriptStore, profile_id: str, asked: dict[str, Any]) -> dict[str, Any]:
	turns, commands = DirectTurns(store), Commands(store)
	try:
		request = Request.validate_python(asked)
		if isinstance(request, RunCommand):
			done = commands.run(profile_id, request.request_id, request.name, request.args)
			return _frame("command_receipt", **asdict(done))
		if isinstance(request, CommandStatus):
			return _frame("command_receipt", **asdict(commands.receipt(profile_id, request.request_id)))
		if isinstance(request, Begin):
			ticket = turns.begin(
				request.session_id, request.request_id, request.revision, request.provider, request.text, profile_id,
				request.branch_id, Fork(request.fork.turn_id) if request.fork else None,
				tuple(dict.fromkeys(request.attachment_ids)),
			)
			return _frame("ticket", **_with_library(ticket))
		if isinstance(request, StatusOf):
			status = turns.status(profile_id, request_id=request.request_id, session_id=request.session_id, branch_id=request.branch_id)
			return _frame("status", **asdict(status) | {"ticket": _with_library(status.ticket) if status.ticket else None})
		turns.require_owner(request.turn_id, profile_id)
		if isinstance(request, Read):
			session_id, branch_id = turns.open_branch(request.turn_id)
			text = read_conversation(
				store, session_id, request.at, request.count, request.text_offset, branch_id=branch_id
			)
			return _frame("read", turn_id=request.turn_id, text=text)
		if isinstance(request, Library):
			session_id, _ = turns.open_branch(request.turn_id)
			if not get_config().tools_enabled:
				raise DirectError("invalid", "BT's tools are turned off.")
			# This runs on a worker thread, which has no loop of its own.
			text = asyncio.run(dispatch_call(request.tool, json.dumps(request.args), default_context(session_id, "text")))
			if isinstance(text, ToolFailure):
				raise DirectError("invalid", text)  # the app shows it as a step that didn't work
			return _frame("read", turn_id=request.turn_id, text=text)
		if isinstance(request, Cancel):
			return _frame("receipt", **asdict(turns.cancel(request.turn_id)))
		receipt = turns.finish(
			request.turn_id, request.revision, request.status, request.text, request.native_ref,
			tuple(step.model_dump() for step in request.steps),
		)
		return _frame("receipt", **asdict(receipt))
	except ValidationError:
		return _error("invalid", UNRECOGNIZED, asked)
	except StaleActions as exc:
		return {**_error(exc.code, str(exc), asked), "stale": exc.stale}
	except DirectError as exc:
		return _error(exc.code, str(exc), asked, exc.revision)
	except Exception as exc:
		# Type only: the frame holds the owner's words.
		log.error("direct turn request failed error_type=%s", type(exc).__name__)
		return _error("failed", FAILED, asked)


# The message is stored by now, so a library that can't be read must not turn the ticket into an error.
def _with_library(ticket: Ticket) -> dict[str, Any]:
	note = titles = None
	if ticket.state == "running":
		said = [turn["text"] for turn in ticket.history if turn["role"] == "user"]
		try:
			note, titles = library_note(" ".join(said[-RECALL_TURNS:]), MAX_LIBRARY_CHARS)
		except Exception as exc:
			log.error("library not read for a ticket error_type=%s", type(exc).__name__)
	return asdict(ticket) | {"library": note, "titles": titles}


def _deletes(asked: dict[str, Any]) -> str | None:
	"""The conversation a frame asks to delete."""
	if asked.get("name") != "delete_conversation":
		return None  # without checking a whole reply twice
	try:
		request = Request.validate_python(asked)
		if isinstance(request, RunCommand) and request.name == "delete_conversation":
			return DeleteConversation.model_validate(request.args).session_id
	except ValidationError:
		pass  # _answer says so
	return None


def _wrong_version(asked: dict[str, Any]) -> bool:
	return type(asked.get("v")) is int and asked["v"] != VERSION


async def _receive(websocket: WebSocket) -> dict[str, Any] | None:
	event = await websocket.receive()
	return None if event["type"] == "websocket.disconnect" else _parse(event.get("text"))


async def _refuse(websocket: WebSocket, frame: dict[str, Any]) -> None:
	await websocket.send_json(frame)
	await websocket.close(code=1008, reason=frame["message"])


@router.websocket("/runtime/v1/ws")
async def direct_socket(websocket: WebSocket) -> None:
	# OriginMiddleware has already rejected cross-site connections.
	await websocket.accept()
	# A reply lost with the socket is asked for again on the next one.
	with suppress(WebSocketDisconnect):
		store = get_store()
		feed = _Feed(websocket, store)
		pushing = asyncio.create_task(feed.push())
		stop = store.listen(feed.wake)
		try:
			with ExitStack() as connected:
				await _serve(websocket, store, feed, connected)
		finally:
			stop()
			pushing.cancel()
			await asyncio.gather(pushing, return_exceptions=True)


class _Feed:
	"""One socket's place in the change feed. Nothing is pushed until the app has read to the end."""

	def __init__(self, websocket: WebSocket, store: TranscriptStore) -> None:
		self._websocket = websocket
		self._store = store
		self._loop = asyncio.get_running_loop()
		self._moved = asyncio.Event()
		self._at: tuple[str, int] | None = None  # the epoch and number the app has, once it's up to date
		self._lock = asyncio.Lock()  # a sync and a push must not both move _at

	# Called on whichever thread wrote.
	def wake(self) -> None:
		with suppress(RuntimeError):  # the loop closed; so has the socket
			self._loop.call_soon_threadsafe(self._moved.set)

	async def sync(self, asked: dict[str, Any]) -> None:
		try:
			request = Sync.model_validate(asked)
		except ValidationError:
			return await self._websocket.send_json(_error("invalid", UNRECOGNIZED, asked))
		async with self._lock:
			self._at = None
			try:
				await self._send(request.epoch, request.after, live=False)
			except WebSocketDisconnect:
				raise
			except Exception as exc:
				log.error("change feed read failed error_type=%s", type(exc).__name__)
				await self._websocket.send_json(_error("failed", FAILED, asked))

	async def push(self) -> None:
		while True:
			await self._moved.wait()
			self._moved.clear()
			async with self._lock:
				if self._at is None:
					continue
				try:
					while self._at and await self._send(*self._at, live=True):
						pass
				except WebSocketDisconnect:
					return
				except Exception as exc:
					# The app notices nothing until its next sync, so end the connection and let it ask again.
					log.warning("change push failed error_type=%s", type(exc).__name__)
					with suppress(Exception):
						await self._websocket.close(code=1011)
					return

	# Sends one page and returns whether more are left. A live page with nothing in it isn't sent.
	async def _send(self, epoch: str, after: int, *, live: bool) -> bool:
		page = await asyncio.to_thread(self._read, epoch, after)
		if page.entries or not live:
			await self._websocket.send_json(_frame("changes", live=live, **asdict(page)))
		if live or not page.more:
			self._at = (page.epoch, page.seq)
		return page.more

	def _read(self, epoch: str, after: int) -> changes.Page:
		with self._store.transaction() as conn:
			return changes.page(conn, epoch, after, limit=changes.PAGE)


async def _serve(websocket: WebSocket, store: TranscriptStore, feed: _Feed, connected: ExitStack) -> None:
	profile_id: str | None = None
	while (asked := await _receive(websocket)) is not None:
		if _wrong_version(asked):
			# In the app's own version, or it couldn't read why.
			refusal = _error("unsupported_version", f"This server speaks version {VERSION}.", asked)
			return await _refuse(websocket, {**refusal, "v": asked["v"]})
		if profile_id is None:
			try:
				profile_id = Hello.model_validate(asked).profile_id
			except ValidationError:
				return await _refuse(websocket, _error("invalid", "Send hello first.", asked))
			connected.enter_context(JOBS.mac(profile_id))
			await websocket.send_json(_frame(
				"ready", profile_id=profile_id, providers=list(get_args(ProviderKey)), claude_models=json.loads(claude_models.in_use()),
			))
			continue
		if asked.get("type") == "sync":
			await feed.sync(asked)
			continue
		if (deleted := _deletes(asked)) is not None:
			await stop_work(store, deleted)
		await websocket.send_json(await asyncio.to_thread(_answer, store, profile_id, asked))
