"""The companion's side of its pipe to the Mac app: one JSON object per line, answered by id.

tests/fixtures/companion/v1.json shows the frames.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

log = logging.getLogger("bt.companion")

VERSION = 1
MAX_LINE_BYTES = 8 * 1024 * 1024  # the same in CompanionProcess.swift
MAX_ID_CHARS = 128
SHUTDOWN_SECONDS = 1.0  # less than the app waits before it sends a signal
COMMANDS = frozenset({"start", "status", "auth", "fit", "compact", "tool_result", "permission_result", "interrupt", "shutdown"})

Frame = dict[str, Any]
Send = Callable[..., Awaitable[None]]


class BadFrame(Exception):
	"""Input that ends the connection. The message is the error code sent to the app."""


async def start_turn(asked: Frame, send: Send) -> Frame:
	"""Run one turn and return the body of its `ended` frame."""
	from bt.companion import direct  # imported late: it loads both providers, which `ready` vouches for

	return await direct.start_turn(asked, send)


async def answer(asked: Frame) -> Frame:
	"""Answer a status, sign-in, fit or compact frame. A body with a `code` is an error."""
	from bt.companion import direct

	try:
		return await {"status": direct.status, "auth": direct.auth, "fit": direct.fit, "compact": direct.compact}[asked["type"]](asked["body"])
	except Exception as error:
		log.error("answer failed kind=%s error_type=%s", asked["type"], type(error).__name__)
		return {"code": "failed"}


def _parse(line: bytes) -> Frame:
	try:
		frame = json.loads(line)
	except (ValueError, RecursionError) as error:
		raise BadFrame("invalid") from error
	if not isinstance(frame, dict) or type(frame.get("v")) is not int:
		raise BadFrame("invalid")
	if frame["v"] != VERSION:
		raise BadFrame("unsupported_version")
	id = frame.get("id")
	known = frame.get("type") in COMMANDS if isinstance(frame.get("type"), str) else False
	if not known or not isinstance(id, str) or not 0 < len(id) <= MAX_ID_CHARS or not isinstance(frame.get("body"), dict):
		raise BadFrame("invalid")
	return frame


async def _read(reader: asyncio.StreamReader) -> Frame | None:
	try:
		line = await reader.readline()
	except ValueError as error:  # longer than the reader's limit
		raise BadFrame("invalid") from error
	return _parse(line) if line.endswith(b"\n") else None  # a cut-off line means the app is gone


# Reports a turn's end exactly once, however it ends. Only `work` is ever cancelled.
async def _report(id: str, work: asyncio.Task[Frame], send: Send) -> None:
	await asyncio.wait({work})
	if work.cancelled():
		body = {"status": "interrupted"}
	elif error := work.exception():
		log.error("turn failed error_type=%s", type(error).__name__)  # type only: the message may hold private text
		body = {"status": "failed", "code": "failed"}
	else:
		body = work.result()
	await send("ended", id, **body)


class _Connection:
	def __init__(self, writer: asyncio.StreamWriter) -> None:
		self._writer = writer
		self._turns: dict[str, asyncio.Task[Frame]] = {}
		self._reports: set[asyncio.Task[None]] = set()
		self._answers: set[asyncio.Task[None]] = set()

	async def send(self, kind: str, id: str, /, **body: Any) -> None:
		self._writer.write(json.dumps({"v": VERSION, "type": kind, "id": id, "body": body}).encode() + b"\n")
		await self._writer.drain()

	async def handle(self, asked: Frame) -> None:
		id = asked["id"]
		match asked["type"]:
			case "start" if id in self._turns:
				await self.send("error", id, code="conflict")
			case "start":
				self._start(asked)
			case "interrupt":
				self._cancel(id)
			case "status" if "provider" not in asked["body"]:
				await self.send("status", id, active=list(self._turns))
			case "status" | "auth" | "fit" | "compact":
				# These run a CLI, so a turn or an interrupt can't be left waiting behind them.
				work = asyncio.create_task(self._answer(asked))
				self._answers.add(work)
				work.add_done_callback(self._answers.discard)
			case "tool_result" | "permission_result":
				from bt.companion import tools

				tools.answer(id, asked["body"])

	async def _answer(self, asked: Frame) -> None:
		body = await answer(asked)
		if "code" in body:
			await self.send("error", asked["id"], code=body["code"])
		else:
			await self.send(asked["type"], asked["id"], **body)

	def _start(self, asked: Frame) -> None:
		id = asked["id"]
		work = asyncio.create_task(start_turn(asked, self.send))
		self._turns[id] = work
		work.add_done_callback(lambda _: self._turns.pop(id))
		report = asyncio.create_task(_report(id, work, self.send))
		self._reports.add(report)
		report.add_done_callback(self._reports.discard)

	# Once only: a second cancel would break into the turn's own cleanup.
	def _cancel(self, id: str) -> None:
		work = self._turns.get(id)
		if work and not work.cancelling():
			work.cancel()

	async def close(self) -> None:
		for id in list(self._turns):
			self._cancel(id)
		for work in self._answers:
			work.cancel()
		if ending := self._reports | self._answers:
			await asyncio.wait(ending, timeout=SHUTDOWN_SECONDS)


async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
	"""Answer the app until it says shutdown, closes the pipe or sends something unreadable."""
	connection = _Connection(writer)
	try:
		await connection.send("ready", "")
		while (asked := await _read(reader)) is not None and asked["type"] != "shutdown":
			await connection.handle(asked)
	except BadFrame as error:
		await connection.send("error", "", code=str(error))
	except ConnectionError:
		pass  # the app is gone
	finally:
		await connection.close()
