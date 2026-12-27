"""Smoke-test one chat provider with a real turn. Manual only, never in CI.

    uv run python scripts/smoke_provider.py [claude|codex|ollama|switch]

Runs in a temporary database. Prints the provider status (no account fields),
the reply, the elapsed time and the tools used. Exit 0 on a completed turn.
Codex reaches BT's tools over /mcp, so for codex this serves BT in-process on a
free loopback port and asks a question that needs memory_search.

`switch` runs one conversation Claude -> Codex -> Claude and prints each turn's
provider, handoff preamble size and elapsed time (never the text).
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time

PROMPT = "Reply with the single word: ready"
TOOL_PROMPT = "Use the memory_search tool to look for notes about plums, then say what you found in one sentence."


async def main(key: str) -> int:
	if key == "switch":
		from codex_live import serving

		async with serving(claude=True):
			return await switch()
	if key != "codex":
		return await smoke(key, PROMPT)
	from codex_live import serving

	async with serving():
		return await smoke(key, TOOL_PROMPT)


async def smoke(key: str, prompt: str) -> int:
	from bt.config import get_config
	from bt.llm.provider import Conversation, TurnIO
	from bt.llm.sessions import SESSIONS
	from bt.llm.status import STATUS
	from bt.llm.turns import answer_turn
	from bt.tools.registry import default_context
	from bt.transcript.store import get_store

	get_config().validate_llm()
	status = await STATUS.get(key)
	print(f"provider={status.key} version={status.version} status={status.status}")
	if status.message:
		print(status.message)
	if status.status != "ready":
		return 1
	if get_config().active_provider != key:
		print(f"active provider is {get_config().active_provider}; set BT_LOCAL=1 for ollama or BT_PROVIDER=codex")
		return 1
	store = get_store()
	session_id = store.new_session("smoke")
	started = time.monotonic()
	try:
		result = await answer_turn(session_id, prompt, None, Conversation(session_id, default_context(session_id, "text")), TurnIO(), None)
	except Exception as exc:
		print(f"turn failed: {type(exc).__name__}")
		return 1
	finally:
		await SESSIONS.discard(session_id, forget_ref=False)
	print(f"reply={result.text!r} elapsed={time.monotonic() - started:.1f}s tools_used={list(result.tools_used)}")
	return 0 if result.text else 1


async def switch() -> int:
	from bt.llm import turns
	from bt.llm.provider import Conversation, TurnIO
	from bt.llm.sessions import SESSIONS
	from bt.llm.status import STATUS
	from bt.tools.registry import default_context
	from bt.transcript.store import get_store

	for key in ("claude", "codex"):
		status = await STATUS.get(key)
		print(f"provider={key} status={status.status}")
		if status.status != "ready":
			return 1
	sizes: list[int] = []
	measure = turns._handoff

	async def measured(*args):
		preamble = await measure(*args)
		sizes.append(len(preamble.encode()) if preamble else 0)
		return preamble

	turns._handoff = measured
	store = get_store()
	session_id = store.new_session("smoke switch")
	conv = Conversation(session_id, default_context(session_id, "text"))
	try:
		for provider in ("claude", "codex", "claude"):
			started = time.monotonic()
			try:
				result = await turns.answer_turn(session_id, PROMPT, None, conv, TurnIO(), None, provider=provider)
			except Exception as exc:
				print(f"turn on {provider} failed: {type(exc).__name__}")
				return 1
			print(f"asked={provider} answered={result.compute} preamble_bytes={sizes[-1]} "
				f"elapsed={time.monotonic() - started:.1f}s")
			if result.compute != provider:  # it fell back, so this didn't test the provider
				return 1
	finally:
		await SESSIONS.close_all()
	return 0


if __name__ == "__main__":
	key = sys.argv[1] if len(sys.argv) > 1 else "claude"
	if key not in ("claude", "codex", "ollama", "switch"):
		sys.exit(__doc__)
	if key in ("codex", "switch"):
		from codex_live import prepare_env

		prepare_env()
	else:
		tmp = tempfile.mkdtemp(prefix="bt-smoke-")
		os.environ["BT_DB_PATH"] = os.path.join(tmp, "smoke.sqlite3")
		os.environ["BT_MEMORY_DIR"] = os.path.join(tmp, "memory")
	if key == "ollama":
		os.environ["BT_LOCAL"] = "1"
	sys.exit(asyncio.run(main(key)))
