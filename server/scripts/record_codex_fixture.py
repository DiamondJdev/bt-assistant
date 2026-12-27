"""Record a real `codex app-server` conversation as a fixture for the fake codex.

Manual only, never in CI: it runs the real CLI on the owner's ChatGPT plan, signed in to
server/codex-home (see docs/DEVELOPMENT.md).

    uv run python scripts/record_codex_fixture.py --out tests/fixtures/codex/text.ndjson --scenario text

Scenarios: text, tool, approval_declined, resume, interrupt. Only messages the provider
handles are kept, ids become fixed UUIDs, and private or path-like values become "<scrubbed>".
Check the output with the grep in docs/DEVELOPMENT.md before committing.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from codex_live import prepare_env, serving  # noqa: E402

PROMPTS = {
	"text": "Reply with the single word: ready",
	"tool": "Use the memory_search tool to look for notes about plums, then say what you found in one sentence.",
	"approval_declined": "Run the shell command `ls` in your working directory and tell me what it printed.",
	"interrupt": "Write a 600-word story about a lighthouse keeper.",
}
NOTIFICATIONS = {
	"item/agentMessage/delta", "item/started", "item/completed", "turn/started", "turn/completed", "error",
	"thread/tokenUsage/updated", "account/rateLimits/updated", "account/login/completed", "thread/closed",
	"serverRequest/resolved",
}
SERVER_REQUESTS = {
	"item/commandExecution/requestApproval", "item/fileChange/requestApproval", "item/tool/requestUserInput",
	"item/permissions/requestApproval", "mcpServer/elicitation/request", "item/tool/call",
	"account/chatgptAuthTokens/refresh", "attestation/generate", "applyPatchApproval", "execCommandApproval",
}
SKIPPED_REQUESTS = {"initialize", "account/read", "account/rateLimits/read"}
SCRUB_KEYS = {
	"email", "userId", "accountId", "userCode", "verificationUrl", "codexHome", "userAgent", "cwd", "path",
	"installationId", "environmentId", "planType", "preview", "message", "command", "reason", "grantRoot",
}
ID_KEYS = {"threadId", "turnId", "itemId", "loginId", "requestId"}
ITEM_FIELDS = ("type", "id", "status", "server", "tool")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


class Scrubber:
	def __init__(self) -> None:
		self.ids: dict[str, str] = {}

	def fixed(self, value: str) -> str:
		if value not in self.ids:
			self.ids[value] = f"00000000-0000-7000-8000-{len(self.ids) + 1:012d}"
		return self.ids[value]

	def __call__(self, value: Any, key: str | None = None) -> Any:
		if isinstance(value, dict):
			if key == "item":
				value = {k: value[k] for k in ITEM_FIELDS if k in value}
			out = {}
			for k, v in value.items():
				if k in ID_KEYS and isinstance(v, str):
					out[k] = self.fixed(v)
				elif k == "id" and key in ("thread", "turn", "item") and isinstance(v, str):
					out[k] = self.fixed(v)
				else:
					out[k] = self(v, k)
			return out
		if isinstance(value, list):
			return [self(v, key) for v in value]
		if isinstance(value, str) and (key in SCRUB_KEYS or value.startswith(("/", "~"))):
			return "<scrubbed>"
		if isinstance(value, str):
			return UUID.sub(lambda m: self.fixed(m.group()), value)
		return value


def to_fixture(tapped: list[tuple[str, dict]]) -> list[dict]:
	scrub = Scrubber()
	lines: list[dict] = []
	skipped: set[Any] = set()
	last_expected: Any = None
	for direction, message in tapped:
		method = message.get("method")
		if direction == "out":
			if method is None:
				lines.append({"replay": "expect_reply", "id": message["id"]})  # BT answering a server request
			elif "id" in message:
				if method in SKIPPED_REQUESTS:
					skipped.add(message["id"])
				else:
					lines.append({"replay": "expect", "method": method})
					last_expected = message["id"]
			continue
		if method is None:
			if message.get("id") in skipped:
				continue
			if message.get("id") != last_expected:
				print(f"dropped a reply out of order (id {message.get('id')})", file=sys.stderr)
				continue
			result = message.get("result")
			if isinstance(result, dict) and "thread" in result:
				result = {"thread": {"id": result["thread"]["id"]}, "model": result.get("model")}
			reply = {"id": "@", "result": result} if "error" not in message else {"id": "@", "error": message["error"]}
			lines.append(scrub(reply))
		elif ("id" in message and method in SERVER_REQUESTS) or ("id" not in message and method in NOTIFICATIONS):
			if method == "item/started" or method == "item/completed":
				if (message.get("params", {}).get("item") or {}).get("type") == "userMessage":
					continue  # carries BT's turn note
			lines.append(scrub(message))
	return lines


async def record(scenario: str) -> list[dict]:
	from bt.approvals import APPROVALS
	from bt.llm import sessions
	from bt.llm.provider import Conversation, TurnIO
	from bt.llm.turns import answer_turn
	from bt.tools.registry import default_context
	from bt.transcript.store import get_store

	tapped: list[tuple[str, dict]] = []
	async with serving(tap=lambda d, m: tapped.append((d, m))):
		store = get_store()
		sid = store.new_session("record")
		conv = Conversation(sid, default_context(sid, "text"))
		APPROVALS.listen(lambda event, row: event == "request" and asyncio.get_running_loop().call_soon(
			APPROVALS.answer, row.id, "decline", None))

		# A turn that fails ends the recording, and nothing is written.
		async def ask(prompt: str, on_delta=None) -> None:
			result = await answer_turn(sid, prompt, None, conv, TurnIO(), on_delta)
			print(f"reply chars={len(result.text)} tools={list(result.tools_used)}", file=sys.stderr)

		if scenario == "resume":
			await ask(PROMPTS["text"])
			await sessions.SESSIONS.discard(sid, forget_ref=False)
			await ask(PROMPTS["tool"])
		elif scenario == "interrupt":
			first = asyncio.Event()

			async def on_delta(_chunk: str) -> None:
				first.set()

			turn = asyncio.create_task(ask(PROMPTS["interrupt"], on_delta))
			started = asyncio.create_task(first.wait())
			await asyncio.wait({turn, started}, return_when=asyncio.FIRST_COMPLETED)
			if turn.done():
				started.cancel()
				await turn
				raise RuntimeError("the turn ended too early")
			turn.cancel()  # what the client's Stop does
			await asyncio.gather(turn, return_exceptions=True)
		else:
			await ask(PROMPTS[scenario])
	return to_fixture(tapped)


def main() -> int:
	parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
	parser.add_argument("--out", required=True)
	parser.add_argument("--scenario", required=True, choices=["text", "tool", "approval_declined", "resume", "interrupt"])
	args = parser.parse_args()
	prepare_env()
	lines = asyncio.run(record(args.scenario))
	Path(args.out).write_text("".join(json.dumps(line) + "\n" for line in lines))
	print(f"wrote {len(lines)} lines to {args.out}", file=sys.stderr)
	return 0


if __name__ == "__main__":
	sys.exit(main())
