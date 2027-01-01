"""Types shared by chat providers. No behaviour lives here."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol

from bt.llm.capabilities import Model
from bt.llm.status import ProviderStatus
from bt.llm.telemetry import TurnMetrics
from bt.tools.registry import ToolContext

if TYPE_CHECKING:
	from pipecat.processors.aggregators.llm_context import LLMContextMessage

	from bt.llm.tool_catalog import CatalogTool


@dataclass(frozen=True)
class Failure:
	kind: Literal["usage_limit", "auth", "crashed", "too_large", "other"]
	message: str
	retryable: bool
	reset_at: float | None = None


@dataclass(frozen=True)
class TextDelta:
	item_id: str
	offset: int  # character offset of chunk within its item
	chunk: str


# A tool call. Arguments and results are not carried. One reported before it's done comes again with the same `call`.
@dataclass(frozen=True)
class ToolItem:
	name: str
	worked: bool | None = None
	call: str = ""


# Part of the summary of its thinking that a model wrote for people to read. An item is one thought.
@dataclass(frozen=True)
class Reasoning:
	item_id: str
	chunk: str


# The provider asked for something a Mac turn may not do, and BT said no.
@dataclass(frozen=True)
class Declined:
	name: str


# A file read or changed, or a command run, by the CLI's own tools. Which one isn't carried.
@dataclass(frozen=True)
class FileStep:
	kind: str  # read, edit or command
	worked: bool
	call: str = ""  # the CLI's id for it, as in Ask


# The provider replaced its session's older messages with a summary.
@dataclass(frozen=True)
class Compacted:
	pass


# How much of a model's window a conversation takes up, in tokens.
@dataclass(frozen=True)
class ContextUse:
	used: int
	window: int


@dataclass(frozen=True)
class TurnEnd:
	status: Literal["completed", "interrupted", "failed"]
	failure: Failure | None = None
	native_ref: str | None = None  # set on a direct turn, which has nowhere else to keep it
	context: ContextUse | None = None  # the same, once the turn completed and if the provider said


ProviderEvent = TextDelta | ToolItem | Reasoning | Declined | FileStep | Compacted | TurnEnd


@dataclass(frozen=True)
class File:
	name: str
	media_type: str
	data: bytes = field(repr=False)

	@property
	def is_image(self) -> bool:
		return self.media_type.startswith("image/")


@dataclass(frozen=True)
class TurnInput:
	text: str
	note: str  # the turn_note(...) string
	history: list[LLMContextMessage]  # ends with the current user message
	preamble: str | None = None
	turn_id: str | None = None  # the stored user turn
	history_bytes: int = 64_000  # room for the preamble
	files: tuple[File, ...] = ()


# The chosen provider failed before any output, so the other one takes the same turn.
@dataclass(frozen=True)
class Fallback:
	from_provider: str
	to_provider: str
	failure: Failure


# A folder on this Mac that a chat may work in, and how much it may do without asking.
@dataclass(frozen=True)
class FileAccess:
	folder: str
	mode: str
	rules: tuple[str, ...] = ()  # commands the owner always allows here, in the provider's own words


# Something a CLI may do only if the owner says so.
@dataclass(frozen=True)
class Ask:
	kind: str  # command, edit, read or other
	title: str  # the command, or what happens to which file
	text: str  # the change, or the CLI's reason
	folder: str = ""  # where a command runs, if not in the chat's folder
	call: str = ""
	rule: str = ""  # what "Always allow" would cover, or empty when it can't be offered


@dataclass(frozen=True)
class Reply:
	allow: bool
	reason: str | None = None
	always: bool = False


# Per-turn hooks. A session outlives a socket, so these come with each turn.
@dataclass(frozen=True)
class TurnIO:
	call_client: Callable[[str, str, str], Awaitable[str]] | None = None
	telemetry: TurnMetrics | None = None
	on_fallback: Callable[[Fallback], Awaitable[None]] | None = None  # before the other provider starts
	ask: Callable[[Ask], Awaitable[Reply]] | None = None  # only on a turn with files


@dataclass(frozen=True)
class Conversation:
	session_id: str
	ctx: ToolContext | None
	client_tools: tuple[dict[str, Any], ...] = ()
	# Exactly these tools and no live questions to the owner: a delegated job.
	tools: tuple[CatalogTool, ...] | None = None
	# Unset leaves the choice to the configuration, then the CLI.
	model: str | None = None
	effort: str | None = None
	summaries: bool = False  # ask for reasoning summaries
	# Where Codex reaches client_tools on a direct turn: address and bearer token. Kept out of repr, so out of logs.
	tool_server: tuple[str, str] | None = field(default=None, repr=False)
	# Set for a temporary chat: the only folder its CLI may keep files in, removed after the turn.
	private_dir: str | None = None
	files: FileAccess | None = None  # unset leaves the CLI without file or command tools
	# Replaces BT's system prompt for one question that no chat keeps. The CLI saves no session. Set `tools` with it, to () for none.
	instructions: str | None = None


class Session(Protocol):
	native_ref: str | None

	# One iterator for the session's life; each turn ends with exactly one TurnEnd.
	def events(self) -> AsyncIterator[ProviderEvent]: ...
	async def start_turn(self, turn: TurnInput, io: TurnIO) -> None: ...
	async def interrupt(self) -> None: ...
	async def context_used(self) -> ContextUse | None: ...  # after a turn completed
	async def close(self) -> None: ...


class Provider(Protocol):
	key: str
	model: str

	async def open_session(self, conv: Conversation, resume_ref: str | None) -> Session: ...
	async def status(self) -> ProviderStatus: ...
	async def models(self) -> list[Model]: ...


class TurnFailed(Exception):
	# output: the turn produced text or ran a tool before it failed. provider: which one failed.
	def __init__(self, failure: Failure, output: bool = False, provider: str | None = None):
		super().__init__(failure.kind)
		self.failure = failure
		self.output = output
		self.provider = provider


# Both subscriptions failed before any output; failures keeps each, in the order tried.
class BothUnavailable(TurnFailed):
	def __init__(self, failures: dict[str, Failure]):
		last = list(failures)[-1]
		super().__init__(failures[last], False, last)
		self.failures = dict(failures)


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
