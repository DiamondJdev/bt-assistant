"""Provider readiness, from the CLIs' own commands only: `claude --version` and `claude auth status --json`,
`codex --version` and the app-server's `account/read`."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import asdict, dataclass, replace
from typing import Any, Literal

import httpx

from bt.config import get_config
from bt.llm import codex_rpc

CLI_TIMEOUT_SECS = 10
CACHE_SECS = 300

NOT_INSTALLED = "The claude CLI is not installed."
SIGNED_OUT = "Claude is signed out. Run `claude auth login` on the server as the BT user."
NOT_SUBSCRIPTION = "Claude is not signed in with a subscription."
CHECK_FAILED = "Could not check Claude's status."

CODEX_NOT_INSTALLED = "The codex CLI is not installed."
CODEX_SIGNED_OUT = "Codex is signed out. Sign in from BT's settings in the Mac app."
CODEX_NOT_CHATGPT = "Codex is not signed in with ChatGPT. Sign in from BT's settings in the Mac app."
CODEX_CHECK_FAILED = "Could not check Codex's status."


@dataclass(frozen=True)
class ProviderStatus:
	key: str
	installed: bool
	version: str | None
	signed_in: bool
	account_label: str | None
	status: Literal["ready", "limited", "error"]
	reset_at: float | None = None
	message: str | None = None

	def wire(self) -> dict[str, Any]:
		return asdict(self)


async def _run(*argv: str) -> str:
	proc = await asyncio.create_subprocess_exec(
		*argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
	)
	try:
		out, _ = await asyncio.wait_for(proc.communicate(), CLI_TIMEOUT_SECS)
	except BaseException:
		if proc.returncode is None:
			proc.kill()
			await proc.wait()
		raise
	if proc.returncode != 0:
		raise ValueError("cli exited with an error")
	return out.decode("utf-8", "replace")


async def claude_status(binary: str) -> ProviderStatus:
	def error(message: str, installed: bool = True, version: str | None = None, signed_in: bool = False) -> ProviderStatus:
		return ProviderStatus("claude", installed, version, signed_in, None, "error", message=message)

	try:
		version_out = await _run(binary, "--version")
	except (FileNotFoundError, PermissionError):
		return error(NOT_INSTALLED, installed=False)
	except (asyncio.TimeoutError, ValueError, OSError):
		return error(CHECK_FAILED)
	version = version_out.split()[0] if version_out.split() else None
	try:
		auth = json.loads(await _run(binary, "auth", "status", "--json"))
		logged_in, method, label = auth["loggedIn"], auth.get("authMethod"), auth.get("subscriptionType")
	except (asyncio.TimeoutError, ValueError, OSError, KeyError, TypeError, AttributeError):
		return error(CHECK_FAILED, version=version)
	if logged_in is not True:
		return error(SIGNED_OUT, version=version)
	if method != "claude.ai":
		return error(NOT_SUBSCRIPTION, version=version)
	return ProviderStatus("claude", True, version, True, label if isinstance(label, str) else None, "ready")


# account/read runs on the one app-server (started if needed) and opens no thread. The email is never kept.
async def codex_status(binary: str, server: codex_rpc.AppServer | None = None) -> ProviderStatus:
	def error(message: str, installed: bool = True, version: str | None = None) -> ProviderStatus:
		return ProviderStatus("codex", installed, version, False, None, "error", message=message)

	try:
		version_out = await _run(binary, "--version")
	except (FileNotFoundError, PermissionError):
		return error(CODEX_NOT_INSTALLED, installed=False)
	except (asyncio.TimeoutError, ValueError, OSError):
		return error(CODEX_CHECK_FAILED)
	version = version_out.split()[-1] if version_out.split() else None
	server = server or codex_rpc.APP_SERVER
	try:
		await server.ensure()
		reply = await server.request("account/read", {})
		account = reply["account"]
	except (codex_rpc.RpcError, codex_rpc.AppServerGone, asyncio.TimeoutError, KeyError, TypeError):
		return error(CODEX_CHECK_FAILED, version=version)
	if account is None:
		return error(CODEX_SIGNED_OUT, version=version)
	if not isinstance(account, dict) or account.get("type") != "chatgpt":
		return error(CODEX_NOT_CHATGPT, version=version)
	plan = account.get("planType")
	return ProviderStatus("codex", True, version, True, plan if isinstance(plan, str) else None, "ready")


async def ollama_status() -> ProviderStatus:
	cfg = get_config()

	def down(message: str) -> ProviderStatus:
		return ProviderStatus("ollama", False, None, False, None, "error", message=message)

	try:
		async with httpx.AsyncClient(timeout=5) as client:
			response = await client.get(cfg.ollama_url("/api/tags"))
			response.raise_for_status()
		names = {m["name"] for m in response.json()["models"]}
	except httpx.HTTPError:
		return down("Ollama is not reachable")
	except (ValueError, KeyError, TypeError):
		return down("Ollama returned an unexpected reply")
	if cfg.ollama_model not in names and f"{cfg.ollama_model}:latest" not in names:
		return down(f"Model {cfg.ollama_model} is not installed")
	return ProviderStatus("ollama", True, None, True, None, "ready")


class StatusBoard:
	def __init__(self) -> None:
		self._cache: dict[str, tuple[float, ProviderStatus]] = {}
		self._limited: dict[str, float | None] = {}
		self._lock = asyncio.Lock()

	async def _check(self, key: str) -> ProviderStatus:
		if key == "ollama":
			return await ollama_status()
		if key == "codex":
			return await codex_status(get_config().codex_bin)
		return await claude_status(get_config().claude_bin)

	async def get(self, key: str) -> ProviderStatus:
		async with self._lock:
			now = time.time()
			hit = self._cache.get(key)
			if hit is None or now - hit[0] >= CACHE_SECS:
				hit = (now, await self._check(key))
				# Errors are not kept, so a fixed sign-in or install shows up on the next check.
				if hit[1].status != "error":
					self._cache[key] = hit
			if key in self._limited:
				reset_at = self._limited[key]
				if reset_at is not None and reset_at <= now:
					del self._limited[key]
				else:
					return replace(hit[1], status="limited", reset_at=reset_at)
			return hit[1]

	def invalidate(self, key: str) -> None:
		self._cache.pop(key, None)

	def mark_limited(self, key: str, reset_at: float | None) -> None:
		self._limited[key] = reset_at
		self._cache.pop(key, None)

	def clear_limited(self, key: str) -> None:
		self._limited.pop(key, None)

	async def active(self) -> list[ProviderStatus]:
		return [await self.get(get_config().active_provider)]

	async def all(self) -> list[ProviderStatus]:
		keys = ["claude", "codex"] + (["ollama"] if get_config().local else [])
		return [await self.get(key) for key in keys]


STATUS = StatusBoard()
