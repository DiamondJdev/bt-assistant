"""Shared by the Codex recorder and smoke test: serve BT in-process so /mcp is reachable.

Manual only. Call prepare_env() before anything reads bt.config (it is cached).
"""

from __future__ import annotations

import asyncio
import os
import socket
import tempfile
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path


def prepare_env() -> Path:
	"""Point BT at a throwaway database beside the real codex-home, on a free loopback port."""
	with socket.socket() as s:
		s.bind(("127.0.0.1", 0))
		port = s.getsockname()[1]
	tmp = Path(tempfile.mkdtemp(prefix="bt-codex-"))
	os.environ["BT_HOST"] = "127.0.0.1"
	os.environ["BT_PORT"] = str(port)
	os.environ["BT_PROVIDER"] = "codex"
	os.environ.pop("BT_LOCAL", None)
	# codex-home is found beside the database, so the throwaway database sits beside the configured one
	# (server/ on a dev machine, /data in the pod) and is removed after.
	state_dir = Path(os.environ.get("BT_DB_PATH", "bt.sqlite3")).resolve().parent
	os.environ["BT_DB_PATH"] = str(state_dir / f".bt-codex-{port}.sqlite3")
	os.environ["BT_MEMORY_DIR"] = str(tmp / "memory")
	return tmp


def cleanup_db() -> None:
	for suffix in ("", "-wal", "-shm"):
		Path(os.environ["BT_DB_PATH"] + suffix).unlink(missing_ok=True)


@asynccontextmanager
async def serving(tap: Callable[[str, dict], None] | None = None, *, claude: bool = False) -> AsyncIterator[None]:
	"""Runs BT's gateway with a fresh app-server (optionally tapped). Only Codex answers, unless `claude`."""
	import uvicorn

	from bt.config import get_config
	from bt.gateway import gateway
	from bt.llm import codex_rpc, sessions
	from bt.llm.claude import ClaudeProvider
	from bt.llm.codex import CodexProvider

	server = codex_rpc.AppServer(tap=tap)
	codex_rpc.APP_SERVER = server
	sessions.SESSIONS = sessions.SessionManager(
		{"codex": CodexProvider(app_server=server)} | ({"claude": ClaudeProvider()} if claude else {})
	)
	cfg = get_config()
	web = uvicorn.Server(uvicorn.Config(gateway.app, host=cfg.host, port=cfg.port, log_level="warning"))
	task = asyncio.create_task(web.serve())
	while not web.started:
		if task.done():
			raise RuntimeError("BT did not start")
		await asyncio.sleep(0.05)
	try:
		yield
	finally:
		await sessions.SESSIONS.close_all()
		web.should_exit = True
		await task
		cleanup_db()
