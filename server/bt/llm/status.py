"""Provider readiness, from the CLIs' own commands only: `claude --version` and `claude auth status --json`,
`codex --version`, `codex login status` and the app-server's `account/read`."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Literal

import httpx

from bt.config import get_config
from bt.llm import codex_rpc

log = logging.getLogger("bt.llm.status")

CLI_TIMEOUT_SECS = 10
CACHE_SECS = 300
# Short, so a fixed sign-in or install shows up soon; invalidate() clears it at once.
ERROR_SECS = 30

NOT_INSTALLED = "The claude CLI is not installed."
SIGNED_OUT = "Claude is signed out. Run `claude auth login` on the server as the BT user."
SIGNED_OUT_ON_MAC = "Claude is signed out. Run `claude auth login` in Terminal."
NOT_SUBSCRIPTION = "Claude is not signed in with a subscription."
CHECK_FAILED = "Could not check Claude's status."

CODEX_NOT_INSTALLED = "The codex CLI is not installed."
# The Mac app's Settings drops " Sign in from BT's settings…" (`ProviderStatus.settingsMessage`); keep them in step.
CODEX_SIGNED_OUT = "Codex is signed out. Sign in from BT's settings in the Mac app."
CODEX_NOT_LOGGED_IN = "Not logged in"  # what `codex login status` prints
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
	# Tells accounts apart within this process. A salted hash, never sent, logged or stored.
	account: int | None = field(default=None, repr=False)

	def wire(self) -> dict[str, Any]:
		return {k: v for k, v in asdict(self).items() if k != "account"}


class CliError(ValueError):
	"""The CLI exited with an error. `output` can hold private text: never log or show it."""

	def __init__(self, output: str):
		super().__init__("cli exited with an error")
		self.output = output


async def _run(
	*argv: str, ok_codes: tuple[int, ...] = (0,), env: dict[str, str] | None = None, stderr: int = asyncio.subprocess.DEVNULL
) -> str:
	proc = await asyncio.create_subprocess_exec(
		*argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=stderr, env=env
	)
	try:
		out, _ = await asyncio.wait_for(proc.communicate(), CLI_TIMEOUT_SECS)
	except BaseException:
		if proc.returncode is None:
			proc.kill()
			await proc.wait()
		raise
	output = out.decode("utf-8", "replace")
	if proc.returncode not in ok_codes:
		raise CliError(output)
	return output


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
		# Signed out, the CLI still prints the JSON but exits 1.
		auth = json.loads(await _run(binary, "auth", "status", "--json", ok_codes=(0, 1)))
		logged_in, method, label = auth["loggedIn"], auth.get("authMethod"), auth.get("subscriptionType")
		email, org = auth.get("email"), auth.get("orgId")
	except (asyncio.TimeoutError, ValueError, OSError, KeyError, TypeError, AttributeError):
		return error(CHECK_FAILED, version=version)
	if logged_in is not True:
		return error(SIGNED_OUT_ON_MAC if get_config().direct else SIGNED_OUT, version=version)
	if method != "claude.ai":
		return error(NOT_SUBSCRIPTION, version=version)
	# One email can belong to several organizations, each with its own limits.
	account = hash((str(email), str(org))) if email or org else None
	return ProviderStatus("claude", True, version, True, label if isinstance(label, str) else None, "ready", account=account)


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
		# A running app-server keeps the account it started with, so only the CLI knows of a sign-out made outside it.
		# It answers on stderr, and exits 1 when signed out or when its home is missing.
		os.makedirs(get_config().codex_home, mode=0o700, exist_ok=True)
		await _run(binary, "login", "status", env=codex_rpc.child_env(), stderr=asyncio.subprocess.STDOUT)
		await server.ensure()
		try:
			reply = await server.request("account/read", {}, CLI_TIMEOUT_SECS)
		except TimeoutError:
			server.retire()  # it may be stuck, but a turn may be running on it
			raise
		account = reply["account"]
	except CliError as exc:
		return error(CODEX_SIGNED_OUT if CODEX_NOT_LOGGED_IN in exc.output else CODEX_CHECK_FAILED, version=version)
	except (codex_rpc.RpcError, codex_rpc.AppServerGone, asyncio.TimeoutError, OSError, ValueError, KeyError, TypeError):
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


Listener = Callable[[list[ProviderStatus]], None]


# Caches each provider's status and tells listeners when one changes. Listeners get the changed
# status only; clients merge by key.
class StatusBoard:
	def __init__(self) -> None:
		self._cache: dict[str, tuple[float, ProviderStatus]] = {}
		# By provider, or by (provider, account) once a check has said whose limit it is.
		self._limited: dict[str | tuple[str, int], float | None] = {}
		self._accounts: dict[str, int | None] = {}  # the last one a check saw
		# Providers that refused their sign-in. Their CLI can still say signed in.
		self.rejected: set[str] = set()
		self.sign_ins = 0  # Codex sign-ins so far, for every provider object: a job has one of its own
		# Goes up when a provider's cached status is dropped, so a check already running isn't kept.
		self._drops: Counter[str] = Counter()
		self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)  # a check can take many seconds
		self._listeners: list[Listener] = []
		self._shown: dict[str, dict[str, Any]] = {}
		self._timers: dict[str, asyncio.TimerHandle] = {}
		self._tasks: set[asyncio.Task] = set()

	def listen(self, listener: Listener) -> Callable[[], None]:
		self._listeners.append(listener)
		# Limits stored while nobody listened have no timer yet. One already past re-checks at once.
		for key in {k if isinstance(k, str) else k[0] for k in self._limited}:
			self._schedule_reset(key, self._current_reset(key))

		def stop() -> None:
			if listener in self._listeners:
				self._listeners.remove(listener)

		return stop

	def _publish(self, status: ProviderStatus) -> None:
		wire = status.wire()
		if self._shown.get(status.key) == wire:
			return
		self._shown[status.key] = wire
		for listener in list(self._listeners):
			try:
				listener([status])
			except Exception as exc:
				log.warning("status listener failed error_type=%s", type(exc).__name__)

	# Re-checks in the background so listeners hear the change. Nobody listening, nothing to do.
	def _refresh(self, key: str, unheard: bool = False) -> None:
		loop = _loop()
		if not (self._listeners or unheard) or loop is None:
			return
		task = loop.create_task(self.get(key))
		self._tasks.add(task)
		task.add_done_callback(self._finished)

	def _finished(self, task: asyncio.Task) -> None:
		self._tasks.discard(task)
		if not task.cancelled() and task.exception() is not None:
			log.warning("status refresh failed error_type=%s", type(task.exception()).__name__)

	async def _check(self, key: str) -> ProviderStatus:
		if key == "ollama":
			return await ollama_status()
		if key == "codex":
			return await codex_status(get_config().codex_bin)
		return await claude_status(get_config().claude_bin)

	async def get(self, key: str) -> ProviderStatus:
		status = await self._get(key)
		# Outside the lock, so a listener cannot hold up a check.
		self._publish(status)
		return status

	async def _get(self, key: str) -> ProviderStatus:
		async with self._locks[key]:
			now = time.time()
			hit = self._cache.get(key)
			ttl = ERROR_SECS if hit and hit[1].status == "error" else CACHE_SECS
			if hit is None or now - hit[0] >= ttl:
				drops = self._drops[key]
				hit = (now, await self._check(key))
				if drops == self._drops[key]:
					self._cache[key] = hit
					self._accounts[key] = hit[1].account or self._accounts.get(key)
			if key in self.rejected and hit[1].signed_in:
				return replace(hit[1], signed_in=False, account_label=None, status="error", message=CODEX_SIGNED_OUT)
			owner = _owner(key, hit[1].account)
			if key in self._limited:
				# A check overtaken by the limit can't say whose it is; the next one will.
				if self._cache.get(key) is hit:
					self._limited[owner] = self._limited.pop(key)
				else:
					owner = key
			if owner in self._limited:
				reset_at = self._limited[owner]
				if reset_at is not None and reset_at <= now:
					del self._limited[owner]
				elif hit[1].status != "error":
					self._schedule_reset(key, reset_at)  # the timer may be another account's
					return replace(hit[1], status="limited", reset_at=reset_at)
			return hit[1]

	def _drop(self, key: str) -> None:
		self._cache.pop(key, None)
		self._drops[key] += 1

	# The account the last check saw, when it could tell.
	def account(self, key: str) -> int | None:
		return self._accounts.get(key)

	def invalidate(self, key: str) -> None:
		self._drop(key)
		self._refresh(key)

	# Codex refused its sign-in. Lasts until clear_rejected(): a new check can't tell.
	def mark_rejected(self, key: str) -> None:
		self.rejected.add(key)
		self.invalidate(key)

	def clear_rejected(self, key: str) -> None:
		self.rejected.discard(key)
		self.invalidate(key)

	def mark_limited(self, key: str, reset_at: float | None) -> None:
		self._limited[key] = reset_at
		self._drop(key)
		# A reset time already past schedules nothing (T3 Code ignores an expired window the same way).
		self._schedule_reset(key, reset_at if reset_at is not None and reset_at > time.time() else None)
		# Claude sign-ins happen outside BT, so ask now whose limit this is, before the owner can switch.
		self._refresh(key, unheard=key == "claude")

	# When the limit of the account last seen signed in ends.
	def _current_reset(self, key: str) -> float | None:
		return self._limited.get(key, self._limited.get(_owner(key, self._accounts.get(key))))

	# Replaces the key's timer, so there is never more than one. None only cancels.
	def _schedule_reset(self, key: str, reset_at: float | None) -> None:
		old = self._timers.pop(key, None)
		if old:
			old.cancel()
		loop = _loop()
		if reset_at is not None and self._listeners and loop is not None:
			self._timers[key] = loop.call_later(reset_at - time.time() + 0.01, self._at_reset, key)

	def _at_reset(self, key: str) -> None:
		self._timers.pop(key, None)
		reset_at = self._current_reset(key)
		if reset_at is not None and reset_at > time.time():  # the wall clock was set back
			self._schedule_reset(key, reset_at)
		else:
			self._refresh(key)

	def clear_limited(self, key: str) -> None:
		self._limited.pop(key, None)
		self._limited.pop(_owner(key, self._accounts.get(key)), None)
		self._schedule_reset(key, None)
		self._refresh(key)

	# What the clients' switch shows.
	async def shown(self) -> list[ProviderStatus]:
		if get_config().local:
			return [await self.get("ollama")]
		return await self._each("claude", "codex")

	async def all(self) -> list[ProviderStatus]:
		return await self._each("claude", "codex", *(["ollama"] if get_config().local else []))

	async def _each(self, *keys: str) -> list[ProviderStatus]:
		return list(await asyncio.gather(*(self.get(key) for key in keys)))


def _owner(key: str, account: int | None) -> str | tuple[str, int]:
	return key if account is None else (key, account)


# Sync callers may run outside the event loop (tests, startup).
def _loop() -> asyncio.AbstractEventLoop | None:
	try:
		return asyncio.get_running_loop()
	except RuntimeError:
		return None


STATUS = StatusBoard()
