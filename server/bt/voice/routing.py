"""Voice streaming through local Ollama."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator

from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.services.ollama.llm import OLLamaLLMService

from bt.config import CONFIG
from bt.personality.system_prompt import recent_user_text, render_system_prompt, turn_note, with_turn_note

CHUNK_TIMEOUT = 60  # seconds to wait for each streamed chunk
# ~4k tokens at ~4 chars/token: with the ~2.3k-token prompt it leaves room for a reply in an 8k context.
MAX_HISTORY_CHARS = 16_000
log = logging.getLogger("bt.voice.routing")
# Qwen3 soft switch; GGUF templates ignore reasoning_effort, and thinking ate the token budget.
NO_THINK = "\n\n/no_think"


def _trim(context: LLMContext, limit: int) -> None:
	# Overflowing the model context lets Ollama shift out the system prompt and tools, so budget by size.
	# Starting on a user turn avoids orphaned replies; an oversized current turn is kept whole.
	messages = context.get_messages()
	sizes = [len(json.dumps(m, default=str)) for m in messages]
	if sum(sizes) <= limit:
		return
	start, total = len(messages), 0
	while start > 0 and total + sizes[start - 1] <= limit:
		start -= 1
		total += sizes[start]
	users = [i for i, m in enumerate(messages) if m.get("role") == "user"]
	start = next((i for i in users if i >= start), users[-1] if users else start)
	context.set_messages(messages[start:])


async def _timed(stream) -> AsyncIterator:
	# The timeout wraps only the provider wait, never a yield, so a slow consumer can't trip it.
	iterator = stream.__aiter__()
	while True:
		try:
			async with asyncio.timeout(CHUNK_TIMEOUT):
				chunk = await anext(iterator)
		except StopAsyncIteration:
			return
		yield chunk


class _TurnNoted:
	# Per-turn facts ride on the outgoing request only, so the stored context stays clean.
	turn_note = ""

	def build_chat_completion_params(self, params_from_context) -> dict:
		params = super().build_chat_completion_params(params_from_context)
		if not self.turn_note:
			return params
		return {**params, "messages": with_turn_note(params["messages"], self.turn_note)}


class RoutedLLMService(_TurnNoted, OLLamaLLMService):
	def __init__(self, session_id: str | None = None) -> None:
		system = render_system_prompt(surface="voice")
		super().__init__(
			base_url=CONFIG.ollama_url("v1"),
			settings=self.Settings(model=CONFIG.ollama_model, system_instruction=system + NO_THINK),
		)
		self.session_id = session_id
		self.compute = "ollama"

	def _refresh_prompt(self, context: LLMContext) -> None:
		# No public per-turn hook: set pipecat's base and recompose so addons and later recomposes keep it.
		# The prompt only changes when memories do; per-turn facts go in the turn note.
		turns = sum(1 for m in context.get_messages() if m.get("role") == "user")
		self._base_system_instruction = render_system_prompt(surface="voice") + NO_THINK
		self._compose_system_instruction()
		self.turn_note = turn_note(recent_user_text(context.get_messages()), session_id=self.session_id, turns=turns, surface="voice")

	async def get_chat_completions(self, context: LLMContext) -> AsyncIterator:
		self._refresh_prompt(context)
		_trim(context, MAX_HISTORY_CHARS)

		async def chunks():
			stream = None
			emitted = False
			try:
				async with asyncio.timeout(CHUNK_TIMEOUT):
					stream = await super(RoutedLLMService, self).get_chat_completions(context)
				async for chunk in _timed(stream):
					delta = chunk.choices[0].delta if chunk.choices else None
					# A tool call is a valid reply even with no text.
					if delta and (delta.content or getattr(delta, "tool_calls", None)):
						emitted = True
					if chunk.choices and getattr(chunk.choices[0], "finish_reason", None):
						log.info("voice reply ended: finish_reason=%s", chunk.choices[0].finish_reason)
					yield chunk
				if not emitted:
					raise ValueError("Provider returned an empty response")
			finally:
				if stream is not None:
					await stream.close()

		return chunks()

	async def cleanup(self) -> None:
		await super().cleanup()
		await self._client.close()
