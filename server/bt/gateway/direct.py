"""/runtime/v1/ws: how the Mac app reserves a turn it runs itself and hands back the result.

Replies come in the order of the requests. Closing the socket leaves an open turn open.
tests/fixtures/direct/v1.json shows every frame.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import suppress
from dataclasses import asdict
from typing import Annotated, Any, Literal, get_args

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator

from bt.gateway.chat_ws import FAILED, UNRECOGNIZED, ChatText, ProviderKey
from bt.transcript.direct import DirectError, DirectTurns
from bt.transcript.store import get_store

log = logging.getLogger("bt.gateway")
router = APIRouter()

VERSION = 1
MAX_REPLY_CHARS = 1_000_000
# JSON takes at most six bytes a character; the rest of a frame is short. bt/main.py gives uvicorn this limit.
MAX_FRAME_BYTES = MAX_REPLY_CHARS * 6 + 4_096

Id = Annotated[str, Field(min_length=1, max_length=128)]
Revision = Annotated[int, Field(ge=0)]


class _Frame(BaseModel):
	model_config = ConfigDict(strict=True)
	v: int = Field(ge=VERSION, le=VERSION)  # a Literal would accept true


# BT has no login: profile_id names an installed app, and its turns are kept apart from other apps'.
class Hello(_Frame):
	type: Literal["hello"]
	profile_id: Id


class Begin(_Frame):
	type: Literal["begin"]
	session_id: str = Field(max_length=128)  # empty starts a conversation
	request_id: Id
	revision: Revision
	provider: ProviderKey
	text: ChatText


class Finish(_Frame):
	type: Literal["finish"]
	turn_id: Id
	revision: Revision
	status: Literal["completed", "failed", "interrupted"]
	text: str = Field(max_length=MAX_REPLY_CHARS)
	native_ref: Id | None


class Cancel(_Frame):
	type: Literal["cancel"]
	turn_id: Id


class StatusOf(_Frame):
	type: Literal["status"]
	request_id: Id | None = None
	session_id: Id | None = None

	@model_validator(mode="after")
	def _one_subject(self) -> StatusOf:
		if (self.request_id is None) == (self.session_id is None):
			raise ValueError("Ask about a request or a conversation")
		return self


Request = TypeAdapter(Annotated[Begin | Finish | Cancel | StatusOf, Field(discriminator="type")])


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


def _answer(turns: DirectTurns, profile_id: str, asked: dict[str, Any]) -> dict[str, Any]:
	try:
		request = Request.validate_python(asked)
		if isinstance(request, Begin):
			ticket = turns.begin(
				request.session_id, request.request_id, request.revision, request.provider, request.text, profile_id
			)
			return _frame("ticket", **asdict(ticket))
		if isinstance(request, StatusOf):
			status = turns.status(profile_id, request_id=request.request_id, session_id=request.session_id)
			return _frame("status", **asdict(status))
		turns.require_owner(request.turn_id, profile_id)
		if isinstance(request, Cancel):
			return _frame("receipt", **asdict(turns.cancel(request.turn_id)))
		receipt = turns.finish(request.turn_id, request.revision, request.status, request.text, request.native_ref)
		return _frame("receipt", **asdict(receipt))
	except ValidationError:
		return _error("invalid", UNRECOGNIZED, asked)
	except DirectError as exc:
		return _error(exc.code, str(exc), asked, exc.revision)
	except Exception as exc:
		# Type only: the frame holds the owner's words.
		log.error("direct turn request failed error_type=%s", type(exc).__name__)
		return _error("failed", FAILED, asked)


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
		await _serve(websocket, DirectTurns(get_store()))


async def _serve(websocket: WebSocket, turns: DirectTurns) -> None:
	profile_id: str | None = None
	while (asked := await _receive(websocket)) is not None:
		if _wrong_version(asked):
			return await _refuse(
				websocket, _error("unsupported_version", f"This server speaks version {VERSION}.", asked)
			)
		if profile_id is None:
			try:
				profile_id = Hello.model_validate(asked).profile_id
			except ValidationError:
				return await _refuse(websocket, _error("invalid", "Send hello first.", asked))
			await websocket.send_json(_frame("ready", profile_id=profile_id, providers=list(get_args(ProviderKey))))
			continue
		await websocket.send_json(await asyncio.to_thread(_answer, turns, profile_id, asked))
