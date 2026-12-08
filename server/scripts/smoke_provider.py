"""Smoke-test one chat provider with a real turn. Manual only, never in CI.

    uv run python scripts/smoke_provider.py [claude|ollama]

Runs in a temporary database. Prints the provider status (no account fields),
the reply, the elapsed time and the tools used. Exit 0 on a completed turn.
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time

PROMPT = "Reply with the single word: ready"


async def main(key: str) -> int:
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
		print(f"active provider is {get_config().active_provider}; set BT_LOCAL=1 for ollama")
		return 1
	store = get_store()
	session_id = store.new_session("smoke")
	started = time.monotonic()
	try:
		result = await answer_turn(session_id, PROMPT, None, Conversation(session_id, default_context(session_id, "text")), TurnIO(), None)
	except Exception as exc:
		print(f"turn failed: {type(exc).__name__}")
		return 1
	finally:
		await SESSIONS.discard(session_id, forget_ref=False)
	print(f"reply={result.text!r} elapsed={time.monotonic() - started:.1f}s tools_used={list(result.tools_used)}")
	return 0 if result.text else 1


if __name__ == "__main__":
	key = sys.argv[1] if len(sys.argv) > 1 else "claude"
	if key not in ("claude", "ollama"):
		sys.exit(__doc__)
	tmp = tempfile.mkdtemp(prefix="bt-smoke-")
	os.environ["BT_DB_PATH"] = os.path.join(tmp, "smoke.sqlite3")
	os.environ["BT_MEMORY_DIR"] = os.path.join(tmp, "memory")
	if key == "ollama":
		os.environ["BT_LOCAL"] = "1"
	sys.exit(asyncio.run(main(key)))
