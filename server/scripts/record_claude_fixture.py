"""Record a real claude CLI session as a replay fixture for tests/test_claude.py.

Manual only, never in CI: it runs the real CLI on the owner's plan.

    uv run python scripts/record_claude_fixture.py OUT.ndjson "prompt" ["prompt" ...]

Writes every CLI-to-SDK line except control traffic. A tools/call becomes a
{"replay": "call_tool"} line, prompts are separated by {"replay": "end_turn"},
and paths, account fields and extra session ids are scrubbed.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from claude_agent_sdk import Transport
from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport
from claude_agent_sdk.types import _configure_can_use_tool

from bt.config import get_config
from bt.llm.claude import ClaudeProvider, claude_options, deny_unlisted
from bt.llm.claude_tools import bt_mcp_server
from bt.llm.provider import Conversation, TurnInput, TurnIO
from bt.llm.turns import run_turn
from bt.tools.registry import default_context

UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
FIXED = {
	"email": "pilot@example.invalid", "orgId": "org-placeholder", "orgName": "Org Placeholder",
	"signature": "",  # opaque thinking signatures
	# Plan usage and cost.
	"rate_limit_info": {"status": "allowed", "resetsAt": 1800000000, "rateLimitType": "five_hour"},
	"total_cost_usd": 0,
	"modelUsage": {},
	"model_usage_since_last_result": {},
	"costUSD": 0,
}
OTHER_SESSION = "00000000-0000-4000-8000-00000000ffff"
# What the CLI found installed on the recording machine; tests never need it.
INVENTORY = {"slash_commands", "terminal_slash_commands", "skills", "agents", "plugins", "capabilities"}
# Machine paths, account state and plan usage.
LOCAL_ONLY = {
	"messaging_socket_path", "startup_timing", "diagnostics", "credential_expires_at",
	"unifiedWindows", "utilization", "overageStatus", "overageDisabledReason", "isUsingOverage",
}


class RecordingTransport(Transport):
	def __init__(self, inner: Transport, rows: list[dict[str, Any]]):
		self._inner, self._rows = inner, rows

	async def connect(self) -> None:
		await self._inner.connect()

	async def write(self, data: str) -> None:
		await self._inner.write(data)

	async def read_messages(self) -> AsyncIterator[dict[str, Any]]:
		async for line in self._inner.read_messages():
			self._record(line)
			yield line

	async def close(self) -> None:
		await self._inner.close()

	def is_ready(self) -> bool:
		return self._inner.is_ready()

	async def end_input(self) -> None:
		await self._inner.end_input()

	def _record(self, line: dict[str, Any]) -> None:
		kind = line.get("type")
		if kind == "control_request":
			request = line.get("request", {})
			message = request.get("message") or {}
			if request.get("subtype") == "mcp_message" and message.get("method") == "tools/call":
				params = message.get("params", {})
				self._rows.append({"replay": "call_tool", "name": params["name"], "arguments": params.get("arguments", {})})
			return
		if kind in ("control_response", "control_cancel_request", "keep_alive"):
			return
		self._rows.append(line)


def scrub(rows: list[dict[str, Any]], cwd: str) -> list[dict[str, Any]]:
	replacements = [(p, "/srv/bt/claude-home") for p in {cwd, os.path.realpath(cwd)}]
	replacements += [(p, "/home/bt") for p in {str(Path.home()), os.path.realpath(Path.home())}]
	first: list[str] = []

	def walk(value: Any, key: str | None = None) -> Any:
		if key in FIXED:
			return FIXED[key]
		if isinstance(value, dict):
			return {k: [] if k in INVENTORY else walk(v, k) for k, v in value.items() if k not in LOCAL_ONLY}
		if isinstance(value, list):
			return [walk(v) for v in value]
		if key == "session_id" and isinstance(value, str) and UUID.match(value):
			first[:] = first or [value]
			return value if value == first[0] else OTHER_SESSION
		if isinstance(value, str):
			for old, new in sorted(replacements, key=lambda r: -len(r[0])):
				value = value.replace(old, new)
		return value

	return [walk(row) for row in rows]


async def record(out: Path, prompts: list[str]) -> None:
	ctx = default_context("record", "text")
	conv = Conversation("record", ctx)
	rows: list[dict[str, Any]] = []

	async def no_prompt() -> AsyncIterator[dict[str, Any]]:
		return
		yield {}

	def transport() -> Transport:
		# The CLI only needs the server's name from these options; the session serves the tools.
		server, allowed = bt_mcp_server(ctx, (), lambda: TurnIO())
		options = _configure_can_use_tool(claude_options(conv, None, server, allowed, deny_unlisted))
		return RecordingTransport(SubprocessCLITransport(prompt=no_prompt(), options=options), rows)

	session = await ClaudeProvider(transport).open_session(conv, None)
	try:
		for i, prompt in enumerate(prompts):
			if i:
				rows.append({"replay": "end_turn"})
			await run_turn(session, "claude", TurnInput(prompt, "", []), TurnIO(), None)
	finally:
		await session.close()
	cwd = str(Path(get_config().claude_cwd).resolve())
	out.write_text("".join(json.dumps(row) + "\n" for row in scrub(rows, cwd)))
	print(f"wrote {len(rows)} lines to {out}")


if __name__ == "__main__":
	if len(sys.argv) < 3:
		sys.exit(__doc__)
	get_config().validate_llm()
	asyncio.run(record(Path(sys.argv[1]), sys.argv[2:]))
