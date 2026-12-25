"""The Mac app's tools, for one turn. Python only carries the calls: the app checks its grants as each one runs."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import socket
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import asdict
from typing import Any

import uvicorn
from mcp.server.transport_security import TransportSecuritySettings

from bt.gateway.mcp import McpEndpoint
from bt.llm.provider import Ask, Conversation, Reply, TurnIO
from bt.llm.tokens import Caller
from bt.llm.tool_catalog import client_catalog
from bt.tools.registry import ToolFailure

log = logging.getLogger("bt.companion")

CALL_SECONDS = 30
_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
Body = dict[str, Any]
Send = Callable[..., Awaitable[None]]

# Calls and questions the app hasn't answered yet, by id, with the turn each belongs to.
_waiting: dict[str, tuple[str, asyncio.Future[Body]]] = {}


def answer(call_id: str, body: Body) -> None:
	"""Take the app's answer to a call. One that is late or repeated has nobody waiting for it."""
	_, waiting = _waiting.pop(call_id, (None, None))
	if waiting and not waiting.done():
		waiting.set_result(body)


def _readable(tool: Any) -> bool:
	return (
		isinstance(tool, dict) and isinstance(tool.get("name"), str) and _NAME.fullmatch(tool["name"]) is not None
		and isinstance(tool.get("description"), str) and isinstance(tool.get("parameters"), dict)
	)


def parse_tools(offered: Any) -> tuple[Body, ...]:
	"""Read a start frame's `tools` into the form providers declare them in. Raises ValueError."""
	if not isinstance(offered, list) or not all(map(_readable, offered)) or len({t["name"] for t in offered}) != len(offered):
		raise ValueError("tools")
	return tuple({"type": "function", "function": tool} for tool in offered)


class TurnTools:
	def __init__(self, turn: str, declared: tuple[Body, ...], send: Send) -> None:
		self.turn = turn
		self.declared = declared
		self.server: tuple[str, str] | None = None  # address and bearer token, when something listens
		self._send = send
		self._open = True

	async def call(self, call_id: str, name: str, raw: str) -> str:
		if not self._open:
			return ToolFailure(f"{name} is not available: its turn has ended.")
		waiting: asyncio.Future[Body] = asyncio.get_running_loop().create_future()
		_waiting[call_id] = (self.turn, waiting)
		try:
			async with asyncio.timeout(CALL_SECONDS):
				await self._send("tool_request", call_id, turn=self.turn, name=name, arguments=json.loads(raw))
				body = await waiting
		except TimeoutError:
			log.warning("app tool timed out name=%s", name)
			return ToolFailure(f"The app did not answer {name} in time.")
		finally:
			_waiting.pop(call_id, None)
		content = body.get("content")
		if not isinstance(content, str):
			return ToolFailure(f"{name} failed: the app's answer was not readable.")
		return content if body.get("ok") is True else ToolFailure(f"{name} failed: {content}")

	async def ask(self, question: Ask) -> Reply:
		"""Wait for the owner, however long that takes. Anything but a clear yes is a no."""
		if not self._open:
			return Reply(False)
		ask_id = secrets.token_hex(16)
		waiting: asyncio.Future[Body] = asyncio.get_running_loop().create_future()
		_waiting[ask_id] = (self.turn, waiting)
		try:
			await self._send("permission_request", ask_id, turn=self.turn, **asdict(question))
			body = await waiting
		finally:
			_waiting.pop(ask_id, None)
		reason = body.get("reason")
		return Reply(body.get("allow") is True, reason if isinstance(reason, str) and reason else None, body.get("always") is True)

	def resolve(self, token: str) -> Caller | None:
		valid = self._open and self.server and secrets.compare_digest(token.encode(), self.server[1].encode())
		return Caller("conversation", self.turn) if valid else None

	def close(self) -> None:
		"""End every waiting call and refuse new ones."""
		self._open = False
		for call_id, (turn, _) in list(_waiting.items()):
			if turn == self.turn:
				answer(call_id, {"ok": False, "content": "the turn has ended."})


class _Server(uvicorn.Server):
	# uvicorn would take over SIGTERM, which has to stop the whole companion.
	@contextmanager
	def capture_signals(self) -> Iterator[None]:
		yield

	# uvicorn's own waits for open requests without a limit, and the turn is over.
	async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
		for server in self.servers:
			server.close()
			server.abort_clients()


# Codex reaches tools only over HTTP. This listens on loopback, on a free port, for one turn.
@asynccontextmanager
async def _listening(tools: TurnTools) -> AsyncIterator[None]:
	entries = client_catalog(Conversation(tools.turn, None, tools.declared), lambda: TurnIO(tools.call))
	listener = socket.create_server(("127.0.0.1", 0))
	host = f"127.0.0.1:{listener.getsockname()[1]}"
	tools.server = (f"http://{host}/mcp", secrets.token_urlsafe(32))
	endpoint = McpEndpoint(tools.resolve, lambda _: entries, TransportSecuritySettings(allowed_hosts=[host]))
	server = _Server(uvicorn.Config(endpoint, interface="asgi3", lifespan="off", log_config=None, access_log=False))
	async with endpoint.running():
		serving = asyncio.create_task(server.serve([listener]))
		try:
			yield
		finally:
			tools.close()
			server.should_exit = True
			with suppress(asyncio.CancelledError):  # an interrupt now is too late, and must not leave it open
				await asyncio.wait({serving})
			await serving


@asynccontextmanager
async def turn_tools(turn: str, declared: tuple[Body, ...], send: Send, *, listen: bool) -> AsyncIterator[TurnTools]:
	"""One turn's tools. Leaving the block ends its calls, its token and its listener."""
	tools = TurnTools(turn, declared, send)
	try:
		if listen and declared:
			async with _listening(tools):
				yield tools
		else:
			yield tools
	finally:
		tools.close()
