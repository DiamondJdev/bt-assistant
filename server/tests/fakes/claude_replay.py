"""Plays a recorded claude CLI session back to the Agent SDK, with no process and no model.

Fixture lines are what the CLI wrote to the SDK, plus directives:
  {"replay": "call_tool", "name": ..., "arguments": {...}}  call a tool on the "bt" SDK MCP server
  {"replay": "end_turn"}                                     wait for the next user message
  {"replay": "wait_interrupt"}                               wait until the SDK sends an interrupt
  {"replay": "can_use_tool", "tool_name": ..., "input": {...}} ask the SDK's can_use_tool callback
  {"replay": "exit", "code": C}                              the process ends (a crash)
  {"replay": "reconnect"}                                    BT closed the session and opened the next one
A transport plays one connection: number `connection` of those that "reconnect" separates.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from claude_agent_sdk import CLIConnectionError, ProcessError, Transport

_CLOSED = object()
_MCP_INIT = {
	"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "replay", "version": "0"},
}


class ReplayTransport(Transport):
	def __init__(
		self, path: str | Path, die_after_lines: int | None = None, answers: dict[str, Any] | None = None, connection: int = 0,
	):
		self._answers = answers or {}  # to control requests, by subtype
		connections: list[list[dict[str, Any]]] = [[]]
		for line in map(json.loads, filter(str.strip, Path(path).read_text().splitlines())):
			if line.get("replay") == "reconnect":
				connections.append([])
			else:
				connections[-1].append(line)
		self._lines = connections[connection]
		self.die_after_lines = die_after_lines
		self.writes: list[dict[str, Any]] = []
		self.tool_results: list[str] = []
		self.tool_errors: list[bool] = []
		self.permission_results: list[dict[str, Any]] = []
		self._out: asyncio.Queue = asyncio.Queue()
		self._users = asyncio.Semaphore(0)
		self._interrupted = asyncio.Event()
		self._pending: dict[str, asyncio.Future] = {}
		self._player: asyncio.Task | None = None
		self._requests = 0

	async def connect(self) -> None:
		self._player = asyncio.create_task(self._play())

	def is_ready(self) -> bool:
		return self._player is not None

	async def end_input(self) -> None:
		pass

	async def close(self) -> None:
		if self._player is not None:
			self._player.cancel()
		self._out.put_nowait(_CLOSED)

	async def write(self, data: str) -> None:
		for raw in data.splitlines():
			if not raw.strip():
				continue
			line = json.loads(raw)
			self.writes.append(line)
			kind = line.get("type")
			if kind == "user":
				self._users.release()
			elif kind == "control_request":
				if line["request"].get("subtype") == "interrupt":
					self._interrupted.set()
				self._out.put_nowait({"type": "control_response", "response": {
					"subtype": "success", "request_id": line["request_id"],
					"response": self._answers.get(line["request"].get("subtype"), {"hook_on_failure_supported": True}),
				}})
			elif kind == "control_response":
				response = line["response"]
				future = self._pending.pop(response["request_id"], None)
				if future is not None and not future.done():
					future.set_result(response)

	async def read_messages(self) -> AsyncIterator[dict[str, Any]]:
		while True:
			item = await self._out.get()
			if item is _CLOSED:
				return
			if isinstance(item, Exception):
				raise item
			yield item

	async def _play(self) -> None:
		await self._users.acquire()
		mcp_ready = False
		for number, line in enumerate(self._lines, 1):
			if self.die_after_lines is not None and number > self.die_after_lines:
				self._out.put_nowait(CLIConnectionError("replay died"))
				return
			directive = line.get("replay")
			if directive == "end_turn":
				await self._users.acquire()
			elif directive == "wait_interrupt":
				await self._interrupted.wait()
			elif directive == "exit":
				self._out.put_nowait(ProcessError("replay ended", exit_code=line["code"]))
				return
			elif directive == "can_use_tool":
				reply = await self._control({
					"subtype": "can_use_tool", "tool_name": line["tool_name"], "input": line.get("input", {}),
					"permission_suggestions": line.get("suggestions"),
					"tool_use_id": line.get("tool_use_id", f"toolu_replay_{number}"),
				})
				self.permission_results.append(reply.get("response", {}))
			elif directive == "call_tool":
				if not mcp_ready:
					await self._mcp({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": _MCP_INIT})
					await self._mcp({"jsonrpc": "2.0", "method": "notifications/initialized"})
					mcp_ready = True
				params = {"name": line["name"], "arguments": line.get("arguments", {})}
				reply = await self._mcp({"jsonrpc": "2.0", "id": number, "method": "tools/call", "params": params})
				self.tool_results.append(_result_text(reply))
				self.tool_errors.append(reply.get("response", {}).get("mcp_response", {}).get("result", {}).get("isError", False))
			else:
				self._out.put_nowait(line)

	# Sends one JSON-RPC message to the SDK's "bt" server and waits for its control_response.
	async def _mcp(self, message: dict[str, Any]) -> dict[str, Any]:
		return await self._control({"subtype": "mcp_message", "server_name": "bt", "message": message})

	# Sends one control request to the SDK and waits for its control_response.
	async def _control(self, request: dict[str, Any]) -> dict[str, Any]:
		self._requests += 1
		request_id = f"replay_{self._requests}"
		future = asyncio.get_running_loop().create_future()
		self._pending[request_id] = future
		self._out.put_nowait({"type": "control_request", "request_id": request_id, "request": request})
		return await future


def _result_text(reply: dict[str, Any]) -> str:
	mcp = reply.get("response", {}).get("mcp_response", {})
	if "error" in mcp or reply.get("subtype") == "error":
		return json.dumps(mcp.get("error") or reply.get("error"))
	return "".join(c.get("text", "") for c in mcp.get("result", {}).get("content", []))
