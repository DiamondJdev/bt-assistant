"""Text replies through local Ollama."""

from __future__ import annotations

import logging
import re
import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any

from openai import AsyncOpenAI

from bt.config import CONFIG
from bt.llm.status import STATUS, ProviderStatus
from bt.llm.streaming import completion_kwargs, stream_complete
from bt.llm.telemetry import CallMetrics, TurnMetrics
from bt.llm.provider import Conversation, EventStream, Failure, TextDelta, ToolItem, TurnEnd, TurnInput, TurnIO
from bt.personality.system_prompt import render_system_prompt, with_turn_note
from bt.tools.registry import ToolContext, ToolFailure, dispatch_call, openai_tools

from pipecat.processors.aggregators.llm_context import LLMContextMessage

log = logging.getLogger("bt.llm")

LLM_TIMEOUT_SECS = 60

_THINK_RE = re.compile(r"<think>.*?(?:</think>|\Z)", re.DOTALL)


def strip_thinking(text: object) -> str:
	# Anything but a string (None, a malformed list) counts as no reply.
	return _THINK_RE.sub("", text).strip() if isinstance(text, str) else ""

# WARN: This could falsely trigger on a valid response
MAX_TOOL_ITERATIONS = 6


@dataclass
class LLMResponse:
	text: str
	compute: str  # always 'ollama'
	tools_used: tuple[str, ...] = ()


@dataclass(frozen=True)
class Endpoint:
	key: str
	model: str
	client: AsyncOpenAI

_PROVIDERS: dict[str, Endpoint] = {}

def _provider(key: str = "ollama") -> Endpoint:
	if key not in _PROVIDERS:
		# Ollama ignores the key, but the SDK insists on one being present.
		client = AsyncOpenAI(base_url=CONFIG.ollama_url("v1"), api_key="ollama", timeout=LLM_TIMEOUT_SECS, max_retries=1)
		_PROVIDERS[key] = Endpoint(key, CONFIG.ollama_model, client)
	return _PROVIDERS[key]


# Returns the whole assistant message including tool calls
async def _complete(
	provider: Endpoint,
	messages: list[Any],
	tools: list[dict[str, Any]] | None = None,
	tool_choice: str | None = None,
	metrics: CallMetrics | None = None,
):
	resp = await provider.client.chat.completions.create(**completion_kwargs(provider, messages, tools, tool_choice))
	if metrics:
		metrics.usage(getattr(resp, "usage", None))
	if not resp.choices:
		raise ValueError(f"{provider.key} returned no choices")
	if metrics:
		message = resp.choices[0].message
		if message.content or message.tool_calls:
			metrics.output()
		if strip_thinking(message.content):
			metrics.visible()
	return resp.choices[0].message


# Respond to a user message with the local Ollama model.
#
# messages is chat history ending with the latest user input, in role/content form.
# note is the per-turn context (see turn_note) that rides on that last message.
async def respond(
	messages: list[LLMContextMessage],
	note: str,
	ctx: ToolContext | None = None,
	*,
	on_delta: Callable[[str], Awaitable[None]] | None = None,
	on_tool: Callable[[str, bool], None] | None = None,
	client_tools: list[dict[str, Any]] | None = None,
	call_client: Callable[[str, str, str], Awaitable[str]] | None = None,
	telemetry: TurnMetrics | None = None,
) -> LLMResponse | None:
	current = _provider()

	working: list[Any] = [
		{"role": "system", "content": render_system_prompt(surface="text")},
		*with_turn_note(messages, note),
	]
	tools = None
	client_names: set[str] = set()
	if ctx is not None and CONFIG.tools_enabled:
		tools = openai_tools() + list(client_tools or ())
		client_names = {t["function"]["name"] for t in client_tools or ()}

	async def request(tool_choice: str | None = None):
		nonlocal active_call
		active_call = telemetry.start_call(current) if telemetry else None
		extra = {"metrics": active_call} if active_call else {}
		try:
			if on_delta is None:
				if tool_choice:
					extra['tool_choice'] = tool_choice
				message = await _complete(current, working, tools, **extra)
			else:
				message = await stream_complete(current, working, tools, tool_choice, on_text=stream_to, **extra)
			if not message.tool_calls and not strip_thinking(message.content):
				raise ValueError(f"{current.key} returned an empty reply")
		except BaseException as exc:
			if active_call:
				active_call.finish('cancelled' if isinstance(exc, asyncio.CancelledError) else 'error')
			raise
		if active_call:
			active_call.finish('completed')
			await telemetry.publish()
		return message

	active_call = None
	stream_to = on_delta
	try:
		for _ in range(MAX_TOOL_ITERATIONS):
			message = await request()

			if not message.tool_calls or ctx is None:
				return _result(message, current, ctx)

			working.append(_assistant_turn(message))
			for call in message.tool_calls:
				name, arguments = call.function.name, call.function.arguments
				started = time.monotonic() if telemetry else None
				try:
					if name in client_names:
						content = await call_client(call.id, name, arguments)
						ctx.used.append(name)
					else:
						content = await dispatch_call(name, arguments, ctx)
				finally:
					if telemetry and active_call:
						telemetry.tool_elapsed(active_call, (time.monotonic() - started) * 1000, client=name in client_names)
				if on_tool:
					on_tool(name, not isinstance(content, ToolFailure))
				if telemetry:
					await telemetry.publish()
				working.append({"role": "tool", "tool_call_id": call.id, "content": content})

		log.warning("tool budget spent after %d rounds, answering without tools", MAX_TOOL_ITERATIONS)
		# Tools stay declared so the tool turns above remain valid; "none" forces prose.
		return _result(await request(tool_choice="none"), current, ctx)
	except Exception as exc:
		if telemetry:
			log.error("LLM response failed turn_id=%s error_type=%s", telemetry.turn_id, type(exc).__name__)
		else:
			log.exception("Unexpected error during LLM response: %s", exc)
		raise

def _assistant_turn(message) -> dict[str, Any]:
	return {
		"role": "assistant",
		"content": message.content or "",
		"tool_calls": [
			{
				"id": call.id,
				"type": "function",
				"function": {
					"name": call.function.name,
					"arguments": call.function.arguments,
				},
			}
			for call in message.tool_calls
		],
	}


def _result(message, provider: Endpoint, ctx: ToolContext | None) -> LLMResponse:
	text = strip_thinking(message.content)
	if not text:
		raise ValueError(f"{provider.key} returned an empty reply")
	return LLMResponse(
		text=text,
		compute=provider.key,
		tools_used=tuple(ctx.used) if ctx else (),
	)


class OllamaSession:
	native_ref = None

	def __init__(self, conv: Conversation):
		self._conv = conv
		self._events = EventStream()
		self._task: asyncio.Task | None = None

	def events(self) -> EventStream:
		return self._events

	async def start_turn(self, turn: TurnInput, io: TurnIO) -> None:
		self._task = asyncio.create_task(self._run(turn, io))

	async def _run(self, turn: TurnInput, io: TurnIO) -> None:
		# One item per model round; a finished tool call closes it.
		item, offset, emitted = 0, 0, False

		async def on_delta(text: str) -> None:
			nonlocal offset, emitted
			if emitted and offset == 0:
				# Keep a new round's text apart from the earlier text.
				self._events.put(TextDelta(f"m{item}", 0, "\n\n"))
				offset = 2
			self._events.put(TextDelta(f"m{item}", offset, text))
			offset += len(text)
			emitted = True

		def on_tool(name: str, worked: bool) -> None:
			nonlocal item, offset
			self._events.put(ToolItem(name, worked))
			item, offset = item + 1, 0

		try:
			# Ollama rebuilds history each turn without tool output, so skill state starts empty too.
			ctx = self._conv.ctx
			if ctx is not None:
				ctx = replace(ctx, loaded_skills=set(), used=[])
			await respond(
				turn.history, turn.note, ctx,
				on_delta=on_delta, on_tool=on_tool,
				client_tools=list(self._conv.client_tools) or None,
				call_client=io.call_client, telemetry=io.telemetry,
			)
			end = TurnEnd("completed")
		except Exception as exc:
			# Error type only; the loop has already logged what it may.
			end = TurnEnd("failed", Failure("other", type(exc).__name__, True))
		self._events.put(end)

	# Emits the turn's TurnEnd only while a turn is running.
	async def interrupt(self) -> None:
		if self._task and not self._task.done():
			self._task.cancel()
			await asyncio.gather(self._task, return_exceptions=True)
			self._events.put(TurnEnd("interrupted"))

	async def close(self) -> None:
		if self._task and not self._task.done():
			self._task.cancel()
			await asyncio.gather(self._task, return_exceptions=True)


class OllamaProvider:
	key = "ollama"
	model = CONFIG.ollama_model

	async def open_session(self, conv: Conversation, resume_ref: str | None) -> OllamaSession:
		return OllamaSession(conv)

	async def status(self) -> ProviderStatus:
		return await STATUS.get("ollama")
