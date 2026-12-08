"""Bearer tokens for /mcp: one per live conversation, plus the owner's long-lived agent token."""

from __future__ import annotations

import hmac
import secrets
from dataclasses import dataclass
from typing import Literal

from bt.config import get_config


@dataclass(frozen=True)
class Caller:
	kind: Literal["conversation", "agent"]
	session_id: str | None


class Tokens:
	def __init__(self) -> None:
		self._by_session: dict[str, str] = {}
		self._by_token: dict[str, str] = {}

	# One token per conversation; reissuing returns the live one.
	def issue(self, session_id: str) -> str:
		token = self._by_session.get(session_id)
		if token is None:
			token = secrets.token_urlsafe(32)
			self._by_session[session_id] = token
			self._by_token[token] = session_id
		return token

	def revoke(self, session_id: str) -> None:
		token = self._by_session.pop(session_id, None)
		if token is not None:
			self._by_token.pop(token, None)

	def resolve(self, token: str) -> Caller | None:
		if not token:
			return None
		session_id = self._by_token.get(token)
		if session_id is not None:
			return Caller("conversation", session_id)
		agent = get_config().mcp_token
		if agent and hmac.compare_digest(token.encode(), agent.encode()):
			return Caller("agent", None)
		return None


TOKENS = Tokens()
