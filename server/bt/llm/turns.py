"""Runs one chat turn against a provider session."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass

from bt.llm.ollama import OllamaProvider
from bt.llm.provider import Conversation, Failure, Session, TextDelta, ToolItem, TurnEnd, TurnFailed, TurnInput, TurnIO
from bt.personality.system_prompt import recent_user_text, turn_note
from bt.transcript.store import TranscriptStore, get_store


INTERRUPT_DRAIN_SECS = 5


@dataclass(frozen=True)
class TurnResult:
	text: str
	compute: str
	tools_used: tuple[str, ...]


async def run_turn(
	session: Session,
	provider_key: str,
	turn: TurnInput,
	io: TurnIO,
	on_delta: Callable[[str], Awaitable[None]] | None,
) -> TurnResult:
	parts: list[str] = []
	tools: list[str] = []
	try:
		await session.start_turn(turn, io)
		async for event in session.events():
			if isinstance(event, TextDelta):
				parts.append(event.chunk)
				if on_delta:
					await on_delta(event.chunk)
			elif isinstance(event, ToolItem):
				tools.append(event.name)
			elif isinstance(event, TurnEnd):
				if event.status == "failed":
					raise TurnFailed(event.failure or Failure("other", "failed", True))
				if event.status == "interrupted":
					raise TurnFailed(Failure("other", "interrupted", True))
				return TurnResult("".join(parts).strip(), provider_key, tuple(tools))
	except asyncio.CancelledError:
		# Leave no stale TurnEnd behind for the session's next turn.
		with suppress(Exception):
			await session.interrupt()
			await asyncio.wait_for(_drain_to_end(session), INTERRUPT_DRAIN_SECS)
		raise
	raise TurnFailed(Failure("crashed", "events ended without a turn end", False))


async def _drain_to_end(session: Session) -> None:
	async for event in session.events():
		if isinstance(event, TurnEnd):
			return


def _user_turns(history: list) -> int:
	return sum(1 for m in history if m.get("role") == "user")


# Stores the user turn, loads history and builds the turn note.
async def prepare_turn(
	session_id: str, text: str, context: str | None, *, store: TranscriptStore | None = None
) -> TurnInput:
	store = store or get_store()
	await asyncio.to_thread(store.add_turn, session_id, "user", text, input_mode="text", context=context)
	history = await asyncio.to_thread(store.as_chat_messages, session_id)
	note = turn_note(recent_user_text(history), session_id=session_id, turns=_user_turns(history), context=context)
	return TurnInput(text, note, history)


# Task 5 replaces this body with the session manager; callers use only this name.
def open_conversation_session(conv: Conversation) -> Awaitable[Session]:
	return OllamaProvider().open_session(conv, None)
