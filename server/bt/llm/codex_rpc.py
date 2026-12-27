"""The one `codex app-server` process: newline-delimited JSON-RPC 2.0 over stdio.

Notifications and server requests go to the sink that owns their threadId. Stderr is
read and dropped (it can hold message text); logs carry exit codes and counts only.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import os
from collections.abc import Callable
from importlib.metadata import PackageNotFoundError, version
from typing import Any, Protocol

from bt.config import _API_KEY_VARS, get_config

logger = logging.getLogger(__name__)

_LINE_LIMIT = 16 * 1024 * 1024
_NOT_HANDLED = {"code": -32601, "message": "Not handled"}
_INTERNAL = {"code": -32603, "message": "Internal error"}
# Global handlers registered under this name run when the process exits.
EXITED = "bt/exited"


class RpcError(Exception):
	def __init__(self, code: int, message: str):
		super().__init__(f"{code}: {message}")
		self.code = code
		self.message = message


class AppServerGone(Exception):
	"""The app-server exited or was killed before answering."""


class NotHandled(Exception):
	"""A sink doesn't serve this request; the app-server gets -32601."""


class ThreadSink(Protocol):
	def on_notification(self, method: str, params: dict) -> None: ...
	async def on_request(self, method: str, params: dict) -> dict: ...
	def on_exit(self) -> None: ...


# Codex features BT keeps off. ChatGPT apps (codex_apps) stay on: BT has no mail or calendar tools.
_DISABLED_FEATURES = ("plugins", "browser_use", "computer_use", "image_generation")


# A Mac turn or a delegated job gets only the tools BT offers it, and Codex runs commands that only read files
# without asking.
_DIRECT_DISABLED = ("shell_tool", "unified_exec", "apps", "view_image", "goals", "hooks", "in_app_browser")


def default_argv(locked: bool = False) -> list[str]:
	locked = locked or get_config().direct
	argv = [get_config().codex_bin, "app-server", "-c", "thread_unload_delay_secs=0"]
	for feature in _DISABLED_FEATURES + (_DIRECT_DISABLED if locked else ()):
		argv += ["-c", f"features.{feature}=false"]
	if locked:
		argv += ["-c", "agents.enabled=false"]  # the multi_agent feature no longer turns sub-agents off
	return argv


def files_argv() -> list[str]:
	"""For chats that work with files: the same, with the shell on. Commands get the owner's own HOME back."""
	argv = [get_config().codex_bin, "app-server", "-c", "thread_unload_delay_secs=0"]
	for feature in _DISABLED_FEATURES + tuple(f for f in _DIRECT_DISABLED if f not in ("shell_tool", "unified_exec")):
		argv += ["-c", f"features.{feature}=false"]
	return [*argv, "-c", "agents.enabled=false", "-c", f"shell_environment_policy.set.HOME={json.dumps(os.path.expanduser('~'))}"]


def _bt_version() -> str:
	try:
		return version("bt-assistant")
	except PackageNotFoundError:
		return "0"


# Codex reads CODEX_API_KEY too; the child must only ever use the ChatGPT sign-in.
_CHILD_STRIPPED = (*_API_KEY_VARS, "CODEX_API_KEY")


def child_env(locked: bool = False) -> dict[str, str]:
	env = {k: v for k, v in os.environ.items() if k not in _CHILD_STRIPPED}
	env["CODEX_HOME"] = get_config().codex_home
	if locked or get_config().direct:
		env["HOME"] = get_config().codex_home  # Codex also reads skills from the real one
	return env


class AppServer:
	def __init__(
		self,
		argv_factory: Callable[[], list[str]] = default_argv,
		timeout_secs: float = 30.0,
		tap: Callable[[str, dict], None] | None = None,
		locked: bool = False,
	):
		self._locked = locked
		self._argv_factory = argv_factory
		self._timeout = timeout_secs
		self._tap = tap
		self._lock = asyncio.Lock()
		self._process: asyncio.subprocess.Process | None = None
		# Request id -> (process it went to, future), so one process's exit fails only its own calls.
		self._pending: dict[int, tuple[asyncio.subprocess.Process, asyncio.Future]] = {}
		self._sinks: dict[str, ThreadSink] = {}
		self._globals: dict[str, list[Callable[[dict], None]]] = {}
		self._ids = itertools.count(1)
		self._tasks: set[asyncio.Task] = set()
		self._retiring = False

	def _running(self) -> bool:
		return self._process is not None and self._process.returncode is None

	async def ensure(self) -> None:
		async with self._lock:
			if self._running():
				return
			cfg = get_config()
			os.makedirs(cfg.codex_home, mode=0o700, exist_ok=True)
			os.makedirs(cfg.codex_cwd, exist_ok=True)
			try:
				process = await asyncio.create_subprocess_exec(
					*self._argv_factory(),
					stdin=asyncio.subprocess.PIPE,
					stdout=asyncio.subprocess.PIPE,
					stderr=asyncio.subprocess.PIPE,
					env=child_env(self._locked),
					limit=_LINE_LIMIT,
				)
			except OSError as exc:
				raise AppServerGone("could not start codex app-server") from exc
			self._spawn(self._read(process))
			self._spawn(self._drain_stderr(process))
			try:
				await self._call(process, "initialize", {
					"clientInfo": {"name": "bt", "version": _bt_version()}, "capabilities": None,
				})
				await self._write(process, {"method": "initialized"})
			except BaseException:
				# An uninitialized process would refuse every request; the next ensure() starts afresh.
				if process.returncode is None:
					process.kill()
					await process.wait()
				raise
			# Only now can request() reach it.
			self._process = process

	# With a timeout, a missing answer raises TimeoutError and leaves the process, and any turn on it, running.
	async def request(self, method: str, params: dict | None, timeout: float | None = None) -> dict:
		process = self._process
		if process is None or process.returncode is not None:
			raise AppServerGone("codex app-server is not running")
		return await self._call(process, method, params, timeout)

	def attach(self, thread_id: str, sink: ThreadSink) -> None:
		self._sinks[thread_id] = sink

	# Only the given sink: a resumed session may already own the thread id again.
	def detach(self, thread_id: str, sink: ThreadSink) -> None:
		if self._sinks.get(thread_id) is sink:
			del self._sinks[thread_id]
			self._stop_retired()

	def on_global(self, method: str, fn: Callable[[dict], None]) -> None:
		self._globals.setdefault(method, []).append(fn)

	def retire(self) -> None:
		"""Stop this process as soon as no session is on it. The next session starts another."""
		self._retiring = self._running() or self._lock.locked()  # locked while it starts
		self._stop_retired()

	def _stop_retired(self) -> None:
		# A session that is opening has a request waiting, but no sink yet.
		if not self._retiring or self._sinks or self._pending or not self._running():
			return
		self._retiring = False
		process, self._process = self._process, None  # at once, so nothing starts on it while it stops
		self._spawn(self._stop(process))
		self._tell_exited()  # `_gone` won't, now that the process isn't the current one

	async def close(self) -> None:
		await self._stop(self._process)

	async def _stop(self, process: asyncio.subprocess.Process | None) -> None:
		if process is None or process.returncode is not None:
			return
		process.terminate()
		try:
			await asyncio.wait_for(process.wait(), 5)
		except TimeoutError:
			process.kill()
			await process.wait()
		await asyncio.sleep(0)  # let the reader run its exit handling

	# -- internals --

	def _spawn(self, coro) -> None:
		task = asyncio.create_task(coro)
		self._tasks.add(task)
		task.add_done_callback(self._tasks.discard)

	async def _call(
		self, process: asyncio.subprocess.Process, method: str, params: dict | None, timeout: float | None = None
	) -> dict:
		request_id = next(self._ids)
		future = asyncio.get_running_loop().create_future()
		self._pending[request_id] = (process, future)
		try:
			await self._write(process, {"id": request_id, "method": method, "params": params})
			return await asyncio.wait_for(future, timeout or self._timeout)
		except TimeoutError:
			if timeout is not None:
				raise
			# Spec: a request with no answer kills the process; the next turn starts a new one.
			logger.warning("codex app-server request timed out (%s); restarting it", method)
			if process.returncode is None:
				process.kill()
				await process.wait()
			raise AppServerGone("codex app-server timed out") from None
		finally:
			self._pending.pop(request_id, None)
			asyncio.get_running_loop().call_soon(self._stop_retired)  # after the caller has attached its session

	async def _write(self, process: asyncio.subprocess.Process, message: dict) -> None:
		if self._tap:
			self._tap("out", message)
		if process.stdin is None or process.returncode is not None:
			raise AppServerGone("codex app-server is not running")
		try:
			process.stdin.write((json.dumps(message) + "\n").encode())
			await process.stdin.drain()
		except (BrokenPipeError, ConnectionResetError) as exc:
			raise AppServerGone("codex app-server closed its input") from exc

	async def _read(self, process: asyncio.subprocess.Process) -> None:
		bad = 0
		assert process.stdout is not None
		try:
			while line := await process.stdout.readline():
				try:
					message = json.loads(line)
				except ValueError:
					bad += 1
					continue
				if not isinstance(message, dict):
					bad += 1
					continue
				if self._tap:
					self._tap("in", message)
				try:
					self._dispatch(process, message)
				except Exception as exc:
					bad += 1
					logger.warning("codex app-server message not understood (%s)", type(exc).__name__)
		except (ValueError, asyncio.LimitOverrunError):
			logger.warning("codex app-server wrote an oversized line")
			process.kill()
		code = await process.wait()
		logger.info("codex app-server exited (code %s, %d unparsed lines)", code, bad)
		self._gone(process)

	def _dispatch(self, process: asyncio.subprocess.Process, message: dict) -> None:
		method = message.get("method")
		if method is None:
			entry = self._pending.get(message.get("id"))
			if entry is None or entry[0] is not process or entry[1].done():
				return
			future = entry[1]
			error = message.get("error")
			if isinstance(error, dict):
				future.set_exception(RpcError(int(error.get("code", 0)), str(error.get("message", ""))))
			else:
				future.set_result(message.get("result") or {})
			return
		params = message.get("params") if isinstance(message.get("params"), dict) else {}
		sink = self._sinks.get(params.get("threadId", ""))
		if "id" in message:
			self._spawn(self._answer(process, message["id"], method, params, sink))
			return
		# When Codex sent it, which can be well before it's read here.
		sent = {"emittedAtMs": message["emittedAtMs"]} if "emittedAtMs" in message else {}
		for fn in self._globals.get(method, ()):
			self._safely(fn, {**params, **sent})
		if sink is not None:
			self._safely(lambda p: sink.on_notification(method, p), params)

	async def _answer(self, process, request_id, method: str, params: dict, sink: ThreadSink | None) -> None:
		reply: dict[str, Any] = {"id": request_id}
		if sink is None:
			reply["error"] = _NOT_HANDLED
		else:
			try:
				reply["result"] = await sink.on_request(method, params)
			except NotHandled:
				reply["error"] = _NOT_HANDLED
			except Exception as exc:
				logger.warning("codex server request failed (%s: %s)", method, type(exc).__name__)
				reply["error"] = _INTERNAL
		try:
			await self._write(process, reply)
		except AppServerGone:
			pass

	@staticmethod
	def _safely(fn: Callable[[dict], None], params: dict) -> None:
		try:
			fn(params)
		except Exception as exc:
			logger.warning("codex notification handler failed (%s)", type(exc).__name__)

	def _gone(self, process: asyncio.subprocess.Process) -> None:
		for owner, future in list(self._pending.values()):
			if owner is process and not future.done():
				future.set_exception(AppServerGone("codex app-server exited"))
		if self._process is not process:
			return
		sinks, self._sinks = list(self._sinks.values()), {}
		for sink in sinks:
			self._safely(lambda _p, s=sink: s.on_exit(), {})
		self._tell_exited()

	def _tell_exited(self) -> None:
		for fn in self._globals.get(EXITED, ()):
			self._safely(fn, {})

	async def _drain_stderr(self, process: asyncio.subprocess.Process) -> None:
		assert process.stderr is not None
		while await process.stderr.read(65536):
			pass


APP_SERVER = AppServer()
# Apart from the other, whose shell stays off. It starts with the first chat that has a folder.
FILES_SERVER = AppServer(files_argv, locked=True)
