"""Device-code sign-in for Codex, through the app-server's own account/login RPCs.

The code and URL go to the owner's client and nowhere else: never into logs.
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from dataclasses import asdict, dataclass, replace
from typing import Any, Literal

from bt.llm import codex_rpc
from bt.llm.status import STATUS

log = logging.getLogger("bt.llm.codex_login")

CANCEL_SECS = 10.0
LOGIN_FAILED = "Sign-in did not finish. Start it again."
LOGIN_CANCELLED = "Sign-in was cancelled."


@dataclass(frozen=True)
class LoginState:
	login_id: str
	user_code: str
	verification_url: str
	state: Literal["pending", "succeeded", "failed"]
	message: str | None = None

	def wire(self) -> dict[str, Any]:
		return asdict(self)


class CodexLogin:
	def __init__(self, server: codex_rpc.AppServer | None = None):
		self._server = server
		self._state: LoginState | None = None
		self._lock = asyncio.Lock()
		self._hooked: weakref.WeakSet = weakref.WeakSet()

	@property
	def server(self) -> codex_rpc.AppServer:
		return self._server or codex_rpc.APP_SERVER

	def current(self) -> LoginState | None:
		return self._state

	# One sign-in at a time: a second start while one is pending returns the same code.
	async def start(self) -> LoginState:
		async with self._lock:
			if self._state is not None and self._state.state == "pending":
				return self._state
			server = self.server
			if server not in self._hooked:
				server.on_global("account/login/completed", self._completed)
				server.on_global(codex_rpc.EXITED, self._exited)
				self._hooked.add(server)
			await server.ensure()
			# The only login type BT ever sends: ChatGPT by device code, never an API key.
			reply = await server.request("account/login/start", {"type": "chatgptDeviceCode"})
			self._state = LoginState(
				str(reply["loginId"]), str(reply["userCode"]), str(reply["verificationUrl"]), "pending",
			)
			log.info("codex sign-in started")
			return self._state

	async def cancel(self) -> LoginState | None:
		state = self._state
		if state is None or state.state != "pending":
			return state
		try:
			await self.server.request("account/login/cancel", {"loginId": state.login_id}, CANCEL_SECS)
		except (codex_rpc.AppServerGone, codex_rpc.RpcError, TimeoutError) as exc:
			log.warning("codex sign-in cancel failed error_type=%s", type(exc).__name__)
		return self._finish(state.login_id, "failed", LOGIN_CANCELLED)

	def _completed(self, params: dict) -> None:
		# Codex's own error text is not passed on.
		ok = params.get("success") is True
		if self._finish(str(params.get("loginId")), "succeeded" if ok else "failed", None if ok else LOGIN_FAILED):
			log.info("codex sign-in finished success=%s", ok)
			STATUS.invalidate("codex")

	def _exited(self, _params: dict) -> None:
		if self._state is not None:
			self._finish(self._state.login_id, "failed", LOGIN_FAILED)

	def _finish(self, login_id: str, state: str, message: str | None) -> LoginState | None:
		current = self._state
		if current is None or current.state != "pending" or current.login_id != login_id:
			return None
		self._state = replace(current, state=state, message=message)
		return self._state


CODEX_LOGIN = CodexLogin()
