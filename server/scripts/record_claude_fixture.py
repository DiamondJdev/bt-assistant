"""Record a real claude CLI session as a replay fixture for the fake CLI (tests/fakes/claude_replay.py).

Manual only, never in CI: it runs the real CLI on the owner's plan. BT_CLAUDE_MODEL picks the model.

    uv run python scripts/record_claude_fixture.py --out tests/fixtures/claude/text.ndjson --scenario text

Writes every CLI-to-SDK line except control traffic, which becomes the directives the fake
describes. Paths, account fields and extra session ids are scrubbed. Check the output with the
grep in docs/DEVELOPMENT.md before committing.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
from collections.abc import AsyncIterator
from contextlib import suppress
from pathlib import Path
from typing import Any

from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient, ProcessError, Transport
from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport
from claude_agent_sdk.types import _configure_can_use_tool

from bt import config
from bt.llm import claude
from bt.llm.provider import Ask, Conversation, FileAccess, Reply, TurnFailed, TurnInput, TurnIO
from bt.llm.turns import run_turn
from bt.tools.registry import default_context

PROMPTS = {
	"text": "Reply with the single word: ready",
	"tool": "Use the memory_search tool to look for notes about coffee, then say what you found in one sentence.",
	"approval_declined": "Run the shell command `touch plums.txt` and tell me in one sentence what happened.",
	"interrupt": "Write a 600-word story about a lighthouse keeper.",
	"crash_mid_turn": "Write a 600-word story about a lighthouse keeper.",
	"resume": "What single word did you reply with before? Answer with that word only.",
}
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
		if any(json.loads(raw).get("request", {}).get("subtype") == "interrupt" for raw in data.splitlines() if raw.strip()):
			self._rows.append({"replay": "wait_interrupt"})
		await self._inner.write(data)

	async def read_messages(self) -> AsyncIterator[dict[str, Any]]:
		try:
			async for line in self._inner.read_messages():
				self._record(line)
				yield line
		except ProcessError as exc:
			self._rows.append({"replay": "exit", "code": exc.exit_code})
			raise

	def kill(self) -> None:
		self._inner._process.kill()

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
			elif request.get("subtype") == "can_use_tool":
				self._rows.append({
					"replay": "can_use_tool", "tool_name": request["tool_name"], "input": request["input"],
					"suggestions": request.get("permission_suggestions"), "tool_use_id": request["tool_use_id"],
				})
			return
		if kind in ("control_response", "control_cancel_request", "keep_alive"):
			return
		self._rows.append(line)


def scrub(rows: list[dict[str, Any]], root: str) -> list[dict[str, Any]]:
	replacements = [(p, "/srv/bt") for p in {root, os.path.realpath(root)}]
	replacements += [(p, "/home/bt") for p in {str(Path.home()), os.path.realpath(Path.home())}]
	first: list[str] = []

	# The owner's other MCP servers, and their tools, are nobody's business.
	def ours(key: str | None, item: Any) -> bool:
		if key == "mcp_servers":
			return item["name"] == "bt"
		return key != "tools" or not item.startswith("mcp__") or item.startswith("mcp__bt__")

	def walk(value: Any, key: str | None = None) -> Any:
		if key in FIXED:
			return FIXED[key]
		if isinstance(value, dict):
			return {k: [] if k in INVENTORY else walk(v, k) for k, v in value.items() if k not in LOCAL_ONLY}
		if isinstance(value, list):
			return [walk(v) for v in value if ours(key, v)]
		if key == "session_id" and isinstance(value, str) and UUID.match(value):
			first[:] = first or [value]
			return value if value == first[0] else OTHER_SESSION
		if isinstance(value, str):
			for old, new in sorted(replacements, key=lambda r: -len(r[0])):
				value = value.replace(old, new)
		return value

	return [walk(row) for row in rows]


async def record(scenario: str, root: Path) -> list[dict[str, Any]]:
	rows: list[dict[str, Any]] = []
	transports: list[RecordingTransport] = []

	async def no_prompt() -> AsyncIterator[dict[str, Any]]:
		return
		yield {}

	def client(options: ClaudeAgentOptions, transport: Transport | None = None) -> ClaudeSDKClient:
		cli = SubprocessCLITransport(prompt=no_prompt(), options=_configure_can_use_tool(options))
		transports.append(RecordingTransport(cli, rows))
		return ClaudeSDKClient(options, transport=transports[-1])

	claude.ClaudeSDKClient = client
	ask_owner = claude.ask_owner
	claude.ask_owner = lambda _, declined=None: ask_owner(None, declined)  # nobody is here to answer
	folder = root / "project"
	folder.mkdir()
	files = FileAccess(str(folder), "read-only") if scenario == "approval_declined" else None
	conv = Conversation("record", default_context("record", "text"), files=files)
	provider = claude.ClaudeProvider()

	async def decline(asked: Ask) -> Reply:
		return Reply(False)

	# A turn that fails ends the recording, and nothing is written.
	async def ask(session: claude.ClaudeSession, prompt: str, on_delta=None) -> None:
		result = await run_turn(session, "claude", TurnInput(prompt, "", []), TurnIO(ask=decline), on_delta)
		print(f"reply chars={len(result.text)} tools={list(result.tools_used)}", file=sys.stderr)

	session = await provider.open_session(conv, None)
	try:
		if scenario == "resume":
			await ask(session, PROMPTS["text"])
			await session.close()
			rows.append({"replay": "reconnect"})
			session = await provider.open_session(conv, session.native_ref)
			await ask(session, PROMPTS["resume"])
		elif scenario in ("interrupt", "crash_mid_turn"):
			first = asyncio.Event()

			async def on_delta(_chunk: str) -> None:
				first.set()

			turn = asyncio.create_task(ask(session, PROMPTS[scenario], on_delta))
			started = asyncio.create_task(first.wait())
			await asyncio.wait({turn, started}, return_when=asyncio.FIRST_COMPLETED)
			if turn.done():
				started.cancel()
				await turn
				raise RuntimeError("the turn ended too early")
			if scenario == "crash_mid_turn":
				transports[-1].kill()
				with suppress(TurnFailed):
					await turn
			else:
				turn.cancel()  # what the client's Stop does
				await asyncio.gather(turn, return_exceptions=True)
				rows.append({"replay": "end_turn"})
				await ask(session, PROMPTS["text"])
		else:
			await ask(session, PROMPTS[scenario])
	finally:
		await session.close()
	return scrub(rows, str(root))


def main() -> int:
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	parser.add_argument("--out", required=True)
	parser.add_argument("--scenario", required=True, choices=list(PROMPTS))
	args = parser.parse_args()
	with tempfile.TemporaryDirectory(prefix="bt-claude-") as made:
		root = Path(made).resolve()
		os.environ |= {
			"BT_DB_PATH": str(root / "bt.sqlite3"), "BT_MEMORY_DIR": str(root / "memory"),
			"BT_SKILLS_DIR": str(root / "skills"), "BT_CLAUDE_CWD": str(root / "claude-home"),
		}
		config._config = None  # importing BT already read the old values
		config.get_config().validate_llm()
		try:
			lines = asyncio.run(record(args.scenario, root))
		finally:
			# The CLI keeps each chat's transcript in a folder named after where it ran.
			for ran_in in ("claude-home", "project"):
				name = re.sub(r"[^A-Za-z0-9]", "-", str(root / ran_in))
				shutil.rmtree(Path.home() / ".claude" / "projects" / name, ignore_errors=True)
	Path(args.out).write_text("".join(json.dumps(line) + "\n" for line in lines))
	print(f"wrote {len(lines)} lines to {args.out}", file=sys.stderr)
	return 0


if __name__ == "__main__":
	sys.exit(main())
