"""Text chat through the owner's Claude subscription, via the claude CLI and the Agent SDK."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import warnings
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from claude_agent_sdk import (
	AssistantMessage,
	CanUseToolShadowedWarning,
	ClaudeAgentOptions,
	ClaudeSDKClient,
	HookMatcher,
	McpSdkServerConfig,
	PermissionResultAllow,
	PermissionResultDeny,
	RateLimitEvent,
	RateLimitInfo,
	ResultMessage,
	StreamEvent,
	SystemMessage,
	ToolResultBlock,
	ToolUseBlock,
	Transport,
	UserMessage,
)

from bt.approvals import APPROVALS
from bt.config import get_config
from bt.llm.capabilities import Controls, Model, Observed, Reading, number
from bt.llm.claude_tools import PREFIX, bt_mcp_server
from bt.llm.file_access import CLAUDE_MODES, CLAUDE_TOOLS, claude_ask, claude_kind, claude_rule, claude_settings
from bt.llm.files import image_blocks, message_text
from bt.llm.provider import (
	Compacted,
	ContextUse,
	Conversation,
	Declined,
	EventStream,
	Failure,
	FileStep,
	Reasoning,
	TextDelta,
	ToolItem,
	TurnEnd,
	TurnInput,
	TurnIO,
)
from bt.llm.status import STATUS, ProviderStatus
from bt.llm.tool_catalog import summarize
from bt.llm.telemetry import CallMetrics
from bt.personality.system_prompt import render_system_prompt
from bt.skill_library import get_skills

log = logging.getLogger("bt.llm")

DECLINED = "The owner declined."
CANCELLED = "Cancelled."
USAGE_LIMIT = "Claude's usage limit was reached."
USAGE_READ_SECS = 10.0
AUTH_FAILED = "Claude rejected the sign-in."
OTHER_ERROR = "Claude returned an error."
# Models that read all four image kinds and sent reasoning summaries when BT tried them (docs/research/mac-11/
# r5-capabilities.md). The CLI doesn't say, so the others get neither until they're tried.
CHECKED = frozenset({
	"claude-opus-5-6", "claude-sonnet-5-6", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5",
})
IMAGE_TOKENS = 4_784  # Anthropic's most for one image on these models
IMAGE_BYTES = 7_500_000  # 10 MB once encoded, Anthropic's most
# The CLI's own memory would keep facts from BT's chats outside BT.
NO_AUTO_MEMORY_ENV = {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
# Back to the folder after each command, so that is where the next one runs, as its card says.
FILES_ENV = {"CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR": "1"}
NO_AUTO_MEMORY_SETTINGS = {"autoMemoryEnabled": False}

TEMPORARY_FACTS = (
	"This turn is delivered as text, not spoken.",
	"This is a temporary chat. BT does not save or remember it, and you have no tools, memories or other conversations in it.",
)

# Intended: BT's own tools are pre-approved; can_use_tool only sees everything else.
warnings.filterwarnings("ignore", category=CanUseToolShadowedWarning)


def claude_options(
	conv: Conversation, resume_ref: str | None, server: McpSdkServerConfig, allowed: list[str], can_use_tool
) -> ClaudeAgentOptions:
	cfg = get_config()
	return ClaudeAgentOptions(
		system_prompt=render_system_prompt(surface="text"),
		tools=CLAUDE_TOOLS if conv.files else [],
		allowed_tools=allowed,
		setting_sources=[],
		strict_mcp_config=True,
		plugins=[],
		mcp_servers={"bt": server},
		permission_mode=CLAUDE_MODES[conv.files.mode] if conv.files else "default",
		can_use_tool=can_use_tool,
		include_partial_messages=True,
		resume=resume_ref,
		cli_path=cfg.claude_bin,
		cwd=conv.files.folder if conv.files else cfg.claude_cwd,
		model=conv.model or cfg.claude_model,
		effort=conv.effort,
		thinking={"type": "adaptive", "display": "summarized"} if conv.summaries else None,
		env=NO_AUTO_MEMORY_ENV | (FILES_ENV if conv.files else {}),
		settings=json.dumps(NO_AUTO_MEMORY_SETTINGS | (claude_settings(conv.files.rules) if conv.files else {})),
		stderr=_drop_stderr,
	)


def private_options(options: ClaudeAgentOptions, folder: str) -> ClaudeAgentOptions:
	"""The same CLI for a temporary chat: no saved session, nothing of BT's or the owner's, and files only in `folder`."""
	config, work, scratch = (Path(folder, name) for name in ("config", "work", "tmp"))
	for path in (config, work, scratch):
		path.mkdir(mode=0o700, exist_ok=True)
	return replace(
		options,
		system_prompt=render_system_prompt(surface="text", tools=[], context=TEMPORARY_FACTS),
		mcp_servers={},
		allowed_tools=[],
		resume=None,
		cwd=str(work),
		extra_args={"no-session-persistence": None},
		env=options.env | {
			"CLAUDE_CODE_SKIP_PROMPT_HISTORY": "1",
			"CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
			"CLAUDE_CONFIG_DIR": str(config),
			# Empty means the owner's own sign-in, whatever the config folder. Undocumented: if a version drops it,
			# Claude says it's signed out and the turn fails.
			"CLAUDE_SECURESTORAGE_CONFIG_DIR": "",
			"TMPDIR": str(scratch),
			"CLAUDE_CODE_TMPDIR": str(scratch),
		},
	)


# CLI stderr can carry account or prompt text, so it never reaches the logs.
def _drop_stderr(line: str) -> None:
	return None


CanUseTool = Callable[[str, dict[str, Any], Any], Awaitable[PermissionResultAllow | PermissionResultDeny]]


# Anything Claude wants beyond BT's own tools becomes a saved request the owner answers.
# None is a delegated job, which has nobody to ask while it runs. Nor has the Mac. There it's declined, and `declined`
# hears the tool's name.
def ask_owner(conversation_id: str | None, declined: Callable[[str], None] | None = None) -> CanUseTool:
	async def can_use_tool(tool_name: str, input: dict[str, Any], context: Any) -> PermissionResultAllow | PermissionResultDeny:
		if tool_name.startswith(PREFIX):
			return PermissionResultAllow()
		if conversation_id is None or get_config().direct:
			if declined:
				declined(tool_name)
			return PermissionResultDeny(message=DECLINED)
		summary = summarize(tool_name, input)
		answer = await APPROVALS.ask(conversation_id, "claude", tool_name, summary)
		if answer.decision in ("accept", "accept_for_session"):
			return PermissionResultAllow()
		if answer.decision == "cancel":
			return PermissionResultDeny(message=CANCELLED, interrupt=True)
		return PermissionResultDeny(message=answer.feedback or DECLINED)

	return can_use_tool


# No sandbox is proven for a skill's scripts, so the owner isn't even asked. A hook, because the CLI doesn't ask about
# a command that a saved rule covers.
def skill_guard(session: ClaudeSession, folder: str) -> dict[str, list[HookMatcher]]:
	async def before_command(given: Any, call_id: str | None, context: Any) -> dict[str, Any]:
		if not get_skills().is_reached_by(str(given["tool_input"].get("command") or ""), folder):
			return {}
		session.refused(call_id)
		session.declined("command")
		return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": DECLINED}}

	return {"PreToolUse": [HookMatcher(matcher="Bash", hooks=[before_command], on_failure="block")]}


# A chat with files asks in the app, which may take as long as the owner does.
def ask_app(session: ClaudeSession, folder: str) -> CanUseTool:
	async def can_use_tool(tool_name: str, input: dict[str, Any], context: Any) -> PermissionResultAllow | PermissionResultDeny:
		if tool_name.startswith(PREFIX):
			return PermissionResultAllow()
		question = replace(claude_ask(tool_name, input, folder), call=context.tool_use_id or "")
		if question.kind == "command":
			question = replace(question, rule=claude_rule(context.suggestions))
		if not question.title or session.io.ask is None:
			session.refused(context.tool_use_id)
			session.declined("command" if question.kind == "command" else tool_name)
			return PermissionResultDeny(message=DECLINED)
		answer = await session.io.ask(question)
		if answer.allow:
			# For the rest of this turn. The app sends the rule with the next one.
			always = [replace(update, destination="session") for update in context.suggestions] if answer.always and question.rule else None
			return PermissionResultAllow(updated_permissions=always)
		session.refused(context.tool_use_id)
		# Bare, the words would look like the tool's own output, and Claude doesn't take orders from that.
		return PermissionResultDeny(message=f"The owner declined and said: {answer.reason}" if answer.reason else DECLINED)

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


# The CLI doesn't say which effort is the default, what input a model takes or how large a file may be.
def model_info(model: dict[str, Any]) -> Model:
	efforts = model.get("supportedEffortLevels")
	if efforts is None and model.get("supportsEffort") is False:
		efforts = []
	checked = model.get("resolvedModel") in CHECKED
	return Model(
		model["value"], model.get("displayName") or model["value"], model["value"] == "default",
		efforts=None if efforts is None else tuple(efforts), native=model.get("resolvedModel"),
		input_types=("text", "image") if checked else None, file_limits={"image": IMAGE_BYTES} if checked else None,
		image_tokens=IMAGE_TOKENS if checked else None, summaries=checked,
		auto=model.get("supportsAutoMode") is True,
	)


def listed(raw: list[dict[str, Any]]) -> list[Model]:
	"""The CLI's models. Its "default" entry repeats one of the others, so that one is marked instead when it's known."""
	models = [model_info(m) for m in raw]
	default = next((m for m in models if m.default), None)
	named = [m for m in models if not m.default]
	same = next((m for m in named if default and default.native and m.native == default.native), None)
	return [replace(m, default=m is same) for m in named] if same else models


# Nothing it says at startup tells whether a turn will bring a reasoning summary.
def controls_from(info: dict[str, Any]) -> Controls:
	commands = info.get("commands")
	if not isinstance(commands, list):
		return Controls()
	return Controls("supported" if any(c.get("name") == "compact" for c in commands) else "unsupported")


# Limit and window behind each of the CLI's names, with the window's minutes.
_LIMITS = {
	"five_hour": ("claude", "five_hour", 300),
	"seven_day": ("claude", "seven_day", 10080),
	"seven_day_opus": ("opus", "seven_day", 10080),
	"seven_day_sonnet": ("sonnet", "seven_day", 10080),
}


def usage_reading(info: RateLimitInfo, now: float) -> Reading | None:
	if not info.rate_limit_type:
		return None
	limit, window, minutes = _LIMITS.get(info.rate_limit_type, (info.rate_limit_type, info.rate_limit_type, None))
	used = number(info.utilization)  # a fraction, and often missing
	if used is None and info.status == "rejected":
		used = 1.0  # refused because all of it is spent
	return Reading(limit, window, minutes, None if used is None else used * 100, number(info.resets_at), "session", now)


def account_readings(limits: dict[str, Any], now: float) -> list[Reading]:
	"""The windows in the CLI's answer about usage. Here percentages are whole and reset times are ISO."""
	return [
		Reading(*limit, number(w.get("utilization")), _epoch(w.get("resets_at")), "account", now)
		for name, limit in _LIMITS.items() if isinstance(w := limits.get(name), dict)
	]


def _epoch(value: Any) -> float | None:
	try:
		return float(round(datetime.fromisoformat(value).timestamp()))  # turns report whole seconds
	except (TypeError, ValueError):
		return None


# The SDK takes a message with more than text only as a stream.
async def _message(content: list[dict[str, Any]]) -> AsyncIterator[dict[str, Any]]:
	yield {"type": "user", "message": {"role": "user", "content": content}, "parent_tool_use_id": None}


class ClaudeSession:
	def __init__(self, model: str, observed: Observed):
		self._observed = observed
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
		self._file_calls: dict[str, str] = {}  # the CLI's own calls that haven't finished, with their kind
		self._tool_calls: dict[str, str] = {}  # the same for BT's tools, with their name
		self._call: CallMetrics | None = None

	async def connect(self, client: ClaudeSDKClient) -> None:
		self._client = client
		await client.connect()
		self._reader = asyncio.create_task(self._read())

	async def server_info(self) -> dict[str, Any]:
		return (await self._client.get_server_info() if self._client else None) or {}

	# ponytail: the Python SDK has no public call for this yet; use it once it does. If a new SDK breaks this, usage
	# still comes from turns.
	async def usage(self) -> dict[str, Any]:
		if self._client is None or self._client._query is None:
			return {}
		# Without skip_behaviors the CLI first reads every local transcript.
		return await self._client._query._send_control_request({"subtype": "get_usage", "skip_behaviors": True})

	# What the CLI's own /context shows. It works this out itself, without asking a model.
	async def context_used(self) -> ContextUse | None:
		if self._client is None:
			return None
		said = await self._client.get_context_usage()
		used = number(said.get("totalTokens"))
		# The CLI may compact well before the model is full. It names that size apart until the next turn uses it.
		sizes = [size for key in ("maxTokens", "autoWindow", "autoWindowAhead") if (size := number(said.get(key)))]
		return ContextUse(int(used), int(min(sizes))) if used is not None and sizes else None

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
			text, images = message_text(turn), image_blocks(turn)
			await self._client.query(_message([*images, {"type": "text", "text": text}]) if images else text)
		except Exception as exc:
			self.dead = True
			log.warning("claude send failed error_type=%s", type(exc).__name__)
			await self._end(TurnEnd("failed", Failure("crashed", type(exc).__name__, True)), "error")

	def refused(self, call_id: str | None) -> None:
		self._file_calls.pop(call_id or "", None)  # the app already shows the answer

	def declined(self, name: str) -> None:
		self._events.put(Declined(name))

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
		elif isinstance(message, SystemMessage) and message.subtype == "compact_boundary" and self._in_turn:
			self._events.put(Compacted())
		elif isinstance(message, StreamEvent):
			self._stream(message.event)
		elif isinstance(message, AssistantMessage):
			for block in message.content:
				if isinstance(block, ToolUseBlock) and block.id not in self._tool_ids:
					self._tool_ids.add(block.id)
					if kind := claude_kind(block.name):
						self._file_calls[block.id] = kind
					else:
						# Before it's done, so a turn that dies in the middle still counts as one that did something.
						self._tool_calls[block.id] = name = block.name.removeprefix(PREFIX)
						self._events.put(ToolItem(name, call=block.id))
		elif isinstance(message, UserMessage) and isinstance(message.content, list):
			for block in message.content:
				if not isinstance(block, ToolResultBlock):
					continue
				if kind := self._file_calls.pop(block.tool_use_id, None):
					self._events.put(FileStep(kind, not block.is_error, block.tool_use_id))
				elif name := self._tool_calls.pop(block.tool_use_id, None):
					self._events.put(ToolItem(name, not block.is_error, block.tool_use_id))
		elif isinstance(message, RateLimitEvent):
			info = message.rate_limit_info
			if reading := usage_reading(info, time.time()):
				self._observed.belongs_to(STATUS.account("claude"))
				self._observed.record(reading)
			if info.status == "rejected":
				self._limited = True
				self._reset_at = info.resets_at
		elif isinstance(message, ResultMessage) and self._in_turn:
			for model, used in (message.model_usage or {}).items():
				self._observed.note_window(model, used.get("contextWindow"))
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
		elif kind == "content_block_delta" and event.get("delta", {}).get("type") == "thinking_delta":
			if text := event["delta"].get("thinking"):  # empty unless a summary was asked for
				self._events.put(Reasoning(f"{self._message_id}:{event.get('index', 0)}", text))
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
		self.controls = Controls()
		self.observed = Observed(self._read_limits)

	@property
	def model(self) -> str:
		return get_config().claude_model or "default"

	async def open_session(self, conv: Conversation, resume_ref: str | None) -> ClaudeSession:
		Path(get_config().claude_cwd).mkdir(parents=True, exist_ok=True)
		session = ClaudeSession(conv.model or self.model, self.observed)
		server, allowed = bt_mcp_server(conv, lambda: session.io)
		asks = (
			ask_app(session, conv.files.folder) if conv.files
			else ask_owner(None if conv.tools is not None else conv.session_id, session.declined)
		)
		options = claude_options(conv, resume_ref, server, allowed, asks)
		if conv.files:
			options = replace(options, hooks=skill_guard(session, conv.files.folder))
		if conv.private_dir:
			options = private_options(options, conv.private_dir)
		transport = self._transport_factory() if self._transport_factory else None
		try:
			await session.connect(ClaudeSDKClient(options, transport=transport))
		except BaseException:
			await session.close()
			raise
		return session

	# The CLI lists its models when it starts, before any message.
	async def models(self) -> list[Model]:
		session = await self.open_session(Conversation("models", None), None)
		try:
			info = await session.server_info()
			self.controls = controls_from(info)
			return listed(info["models"])  # raises when it didn't say, which isn't "none"
		finally:
			await session.close()

	# The CLI answers this without a message, so it costs none of the subscription.
	async def _read_limits(self) -> bool:
		asked_at, drops = time.time(), self.observed.drops
		async with asyncio.timeout(USAGE_READ_SECS):
			session = await self.open_session(Conversation("usage", None), None)
			try:
				reply = await session.usage()
			finally:
				await session.close()
		if drops != self.observed.drops:
			return False  # the account changed meanwhile
		if reply.get("rate_limits_available") is False:
			self.observed.record_all([], asked_at)  # this account has none
			return True
		limits = reply.get("rate_limits")
		if not isinstance(limits, dict) or not any(name in limits for name in _LIMITS):
			return False
		# Not record_all: turns also report limits this doesn't list.
		self.observed.record(*account_readings(limits, asked_at))
		return True

	async def status(self) -> ProviderStatus:
		return await STATUS.get("claude")
