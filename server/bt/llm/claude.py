"""Text chat through the owner's Claude subscription, via the claude CLI and the Agent SDK."""

from __future__ import annotations

import asyncio
import json
import logging
import warnings
from collections.abc import Awaitable, Callable
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from claude_agent_sdk import (
	AssistantMessage,
	CanUseToolShadowedWarning,
	ClaudeAgentOptions,
	ClaudeSDKClient,
	McpSdkServerConfig,
	PermissionResultAllow,
	PermissionResultDeny,
	RateLimitEvent,
	ResultMessage,
	StreamEvent,
	SystemMessage,
	ToolUseBlock,
	Transport,
)

from bt.approvals import APPROVALS
from bt.config import get_config
from bt.llm.claude_tools import PREFIX, bt_mcp_server
from bt.llm.provider import Conversation, EventStream, Failure, TextDelta, ToolItem, TurnEnd, TurnInput, TurnIO
from bt.llm.status import STATUS, ProviderStatus
from bt.llm.tool_catalog import summarize
from bt.llm.telemetry import CallMetrics
from bt.personality.system_prompt import render_system_prompt

log = logging.getLogger("bt.llm")

DECLINED = "The owner declined."
CANCELLED = "Cancelled."
USAGE_LIMIT = "Claude's usage limit was reached."
AUTH_FAILED = "Claude rejected the sign-in."
OTHER_ERROR = "Claude returned an error."
# The CLI's own memory would keep facts from BT's chats outside BT.
NO_AUTO_MEMORY_ENV = {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
NO_AUTO_MEMORY_SETTINGS = json.dumps({"autoMemoryEnabled": False})

# Intended: BT's own tools are pre-approved; can_use_tool only sees everything else.
warnings.filterwarnings("ignore", category=CanUseToolShadowedWarning)


def claude_options(
	conv: Conversation, resume_ref: str | None, server: McpSdkServerConfig, allowed: list[str], can_use_tool
) -> ClaudeAgentOptions:
	cfg = get_config()
	return ClaudeAgentOptions(
		system_prompt=render_system_prompt(surface="text"),
		tools=[],
		allowed_tools=allowed,
		setting_sources=[],
		strict_mcp_config=True,
		plugins=[],
		mcp_servers={"bt": server},
		permission_mode="default",
		can_use_tool=can_use_tool,
		include_partial_messages=True,
		resume=resume_ref,
		cli_path=cfg.claude_bin,
		cwd=cfg.claude_cwd,
		model=conv.model or cfg.claude_model,
		effort=conv.effort,
		env=NO_AUTO_MEMORY_ENV,
		settings=NO_AUTO_MEMORY_SETTINGS,
		stderr=_drop_stderr,
	)


# CLI stderr can carry account or prompt text, so it never reaches the logs.
def _drop_stderr(line: str) -> None:
	return None


CanUseTool = Callable[[str, dict[str, Any], Any], Awaitable[PermissionResultAllow | PermissionResultDeny]]


# Anything Claude wants beyond BT's own tools becomes a saved request the owner answers.
def ask_owner(conversation_id: str) -> CanUseTool:
	async def can_use_tool(tool_name: str, input: dict[str, Any], context: Any) -> PermissionResultAllow | PermissionResultDeny:
		if tool_name.startswith(PREFIX):
			return PermissionResultAllow()
		if get_config().direct:
			return PermissionResultDeny(message=DECLINED)
		summary = summarize(tool_name, input)
		answer = await APPROVALS.ask(conversation_id, "claude", tool_name, summary)
		if answer.decision in ("accept", "accept_for_session"):
			return PermissionResultAllow()
		if answer.decision == "cancel":
			return PermissionResultDeny(message=CANCELLED, interrupt=True)
		return PermissionResultDeny(message=answer.feedback or DECLINED)

	return can_use_tool


def _failure(result: ResultMessage, reset_at: float | None, limited: bool) -> Failure:
	if result.api_error_status == 429 or limited:
		if reset_at is None:
			# A limit with no reset time would never clear; re-check status instead.
			STATUS.invalidate("claude")
		else:
			STATUS.mark_limited("claude", reset_at)
		return Failure("usage_limit", USAGE_LIMIT, True, reset_at)
	if result.api_error_status in (401, 403):
		STATUS.invalidate("claude")
		return Failure("auth", AUTH_FAILED, False)
	return Failure("other", OTHER_ERROR, True)


def model_info(model: dict[str, Any]) -> dict[str, Any]:
	return {
		"id": model["value"], "name": model.get("displayName") or model["value"], "default": model["value"] == "default",
		"efforts": model.get("supportedEffortLevels") or [], "context": None,
	}


class ClaudeSession:
	def __init__(self, model: str):
		self.native_ref: str | None = None
		self.dead = False
		self.io = TurnIO()
		self._model = model
		self._events = EventStream()
		self._client: ClaudeSDKClient | None = None
		self._reader: asyncio.Task | None = None
		self._in_turn = False
		self._begin_turn_state()

	def _begin_turn_state(self) -> None:
		self._interrupting = False
		self._limited = False
		self._reset_at: float | None = None
		self._message_id = ""
		self._offsets: dict[str, int] = {}
		self._tool_ids: set[str] = set()
		self._call: CallMetrics | None = None

	async def connect(self, client: ClaudeSDKClient) -> None:
		self._client = client
		await client.connect()
		self._reader = asyncio.create_task(self._read())

	async def server_info(self) -> dict[str, Any]:
		return (await self._client.get_server_info() if self._client else None) or {}

	def events(self) -> EventStream:
		return self._events

	async def start_turn(self, turn: TurnInput, io: TurnIO) -> None:
		# The last turn's result never came; a late one would end this turn.
		desync = self._in_turn
		self.dead = self.dead or desync
		self._begin_turn_state()
		self.io = io
		self._in_turn = True
		if io.telemetry:
			self._call = io.telemetry.start_call(SimpleNamespace(key="claude", model=self._model))
		if self.dead or self._client is None:
			reason = "SessionDesync" if desync else "SessionDead"
			await self._end(TurnEnd("failed", Failure("crashed", reason, True)), "error")
			return
		try:
			await self._client.query("\n\n".join(p for p in (turn.preamble, turn.text, turn.note) if p))
		except Exception as exc:
			self.dead = True
			log.warning("claude send failed error_type=%s", type(exc).__name__)
			await self._end(TurnEnd("failed", Failure("crashed", type(exc).__name__, True)), "error")

	# The CLI answers an interrupt with a result, which becomes this turn's only TurnEnd.
	async def interrupt(self) -> None:
		if not self._in_turn or self._client is None:
			return
		self._interrupting = True
		try:
			await self._client.interrupt()
		except Exception as exc:
			log.warning("claude interrupt failed error_type=%s", type(exc).__name__)

	async def close(self) -> None:
		if self._client is not None:
			with suppress(Exception):
				await self._client.disconnect()
		if self._reader is not None:
			self._reader.cancel()
			await asyncio.gather(self._reader, return_exceptions=True)

	async def _read(self) -> None:
		assert self._client is not None
		reason = "StreamEnded"
		try:
			async for message in self._client.receive_messages():
				await self._handle(message)
		except Exception as exc:
			reason = type(exc).__name__
		self.dead = True
		if self._in_turn:
			log.warning("claude session ended mid-turn error_type=%s", reason)
			await self._end(TurnEnd("failed", Failure("crashed", reason, True)), "error")

	async def _handle(self, message: Any) -> None:
		if isinstance(message, SystemMessage) and message.subtype == "init":
			self.native_ref = message.data.get("session_id") or self.native_ref
		elif isinstance(message, StreamEvent):
			self._stream(message.event)
		elif isinstance(message, AssistantMessage):
			for block in message.content:
				if isinstance(block, ToolUseBlock) and block.id not in self._tool_ids:
					self._tool_ids.add(block.id)
					self._events.put(ToolItem(block.name.removeprefix(PREFIX)))
		elif isinstance(message, RateLimitEvent) and message.rate_limit_info.status == "rejected":
			self._limited = True
			self._reset_at = message.rate_limit_info.resets_at
		elif isinstance(message, ResultMessage) and self._in_turn:
			if self._call:
				usage = message.usage or {}
				self._call.usage(SimpleNamespace(
					prompt_tokens=usage.get("input_tokens"), completion_tokens=usage.get("output_tokens")
				))
			if self._interrupting:
				await self._end(TurnEnd("interrupted"), "cancelled")
			elif not message.is_error:
				self.native_ref = message.session_id
				STATUS.clear_limited("claude")
				await self._end(TurnEnd("completed"), "completed")
			else:
				failure = _failure(message, self._reset_at, self._limited)
				log.warning("claude turn failed kind=%s status=%s", failure.kind, message.api_error_status)
				await self._end(TurnEnd("failed", failure), "error")

	def _stream(self, event: dict[str, Any]) -> None:
		kind = event.get("type")
		if kind == "message_start":
			self._message_id = event.get("message", {}).get("id", "")
		elif kind == "content_block_delta" and event.get("delta", {}).get("type") == "text_delta":
			item = f"{self._message_id}:{event.get('index', 0)}"
			if item not in self._offsets:
				if self._offsets:
					# Keep text after a tool call apart from the text before it.
					self._events.put(TextDelta(item, 0, "\n\n"))
				elif self._call:
					self._call.output()
					self._call.visible()
				self._offsets[item] = 2 if self._offsets else 0
			text = event["delta"].get("text", "")
			self._events.put(TextDelta(item, self._offsets[item], text))
			self._offsets[item] += len(text)

	# Queues the TurnEnd before telemetry, so a failed publish cannot lose it.
	async def _end(self, end: TurnEnd, status: str) -> None:
		self._in_turn = False
		self._events.put(end)
		if self._call and self.io.telemetry:
			try:
				self._call.finish(status)
				await self.io.telemetry.publish()
			except Exception as exc:
				log.warning("claude telemetry publish failed error_type=%s", type(exc).__name__)


class ClaudeProvider:
	key = "claude"

	def __init__(self, transport_factory: Callable[[], Transport] | None = None):
		self._transport_factory = transport_factory

	@property
	def model(self) -> str:
		return get_config().claude_model or "default"

	async def open_session(self, conv: Conversation, resume_ref: str | None) -> ClaudeSession:
		Path(get_config().claude_cwd).mkdir(parents=True, exist_ok=True)
		session = ClaudeSession(conv.model or self.model)
		server, allowed = bt_mcp_server(conv.ctx, conv.client_tools, lambda: session.io)
		options = claude_options(conv, resume_ref, server, allowed, ask_owner(conv.session_id))
		transport = self._transport_factory() if self._transport_factory else None
		try:
			await session.connect(ClaudeSDKClient(options, transport=transport))
		except BaseException:
			await session.close()
			raise
		return session

	# The CLI lists its models when it starts, before any message.
	async def models(self) -> list[dict[str, Any]]:
		session = await self.open_session(Conversation("models", None), None)
		try:
			return [model_info(m) for m in (await session.server_info()).get("models", [])]
		finally:
			await session.close()

	async def status(self) -> ProviderStatus:
		return await STATUS.get("claude")
