"""Types shared by chat providers. No behaviour lives here."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from pipecat.processors.aggregators.llm_context import LLMContextMessage

from bt.llm.status import ProviderStatus
from bt.llm.telemetry import TurnMetrics
from bt.tools.registry import ToolContext


@dataclass(frozen=True)
class Failure:
	kind: Literal["usage_limit", "auth", "crashed", "other"]
	message: str
	retryable: bool
	reset_at: float | None = None


@dataclass(frozen=True)
class TextDelta:
	item_id: str
	offset: int  # character offset of chunk within its item
	chunk: str


# A finished tool call. Arguments and results are not carried.
@dataclass(frozen=True)
class ToolItem:
	name: str


@dataclass(frozen=True)
class TurnEnd:
	status: Literal["completed", "interrupted", "failed"]
	failure: Failure | None = None


ProviderEvent = TextDelta | ToolItem | TurnEnd


@dataclass(frozen=True)
class TurnInput:
	text: str
	note: str  # the turn_note(...) string
	history: list[LLMContextMessage]  # ends with the current user message
	preamble: str | None = None
	turn_id: str | None = None  # the stored user turn


# Per-turn hooks. A session outlives a socket, so these come with each turn.
@dataclass(frozen=True)
class TurnIO:
	call_client: Callable[[str, str, str], Awaitable[str]] | None = None
	telemetry: TurnMetrics | None = None


@dataclass(frozen=True)
class Conversation:
	session_id: str
	ctx: ToolContext | None
	client_tools: tuple[dict[str, Any], ...] = ()


class Session(Protocol):
	native_ref: str | None

	# One iterator for the session's life; each turn ends with exactly one TurnEnd.
	def events(self) -> AsyncIterator[ProviderEvent]: ...
	async def start_turn(self, turn: TurnInput, io: TurnIO) -> None: ...
	async def interrupt(self) -> None: ...
	async def close(self) -> None: ...


class Provider(Protocol):
	key: str
	model: str

	async def open_session(self, conv: Conversation, resume_ref: str | None) -> Session: ...
	async def status(self) -> ProviderStatus: ...


class TurnFailed(Exception):
	# output: the turn produced text or ran a tool before it failed.
	def __init__(self, failure: Failure, output: bool = False):
		super().__init__(failure.kind)
		self.failure = failure
		self.output = output


# An event queue that is its own async iterator, so a cancelled read leaves it usable.
class EventStream:
	def __init__(self) -> None:
		self._queue: asyncio.Queue[ProviderEvent] = asyncio.Queue()

	def put(self, event: ProviderEvent) -> None:
		self._queue.put_nowait(event)

	def __aiter__(self) -> EventStream:
		return self

	async def __anext__(self) -> ProviderEvent:
		return await self._queue.get()
