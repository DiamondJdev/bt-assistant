"""
Renders SOUL.md into a system prompt.

Voice reference: BT-7274 (Titanfall 2). Go play the game, its awesome
"""

from __future__ import annotations

import logging
import platform
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path

from bt.config import CONFIG
from bt.library import get_memory, recall
from bt.skill_library import fitting, get_skills

log = logging.getLogger("bt.personality")

SOUL_PATH = Path(__file__).with_name("SOUL.md")
TOOLS_MARKER = "<!-- bt:tools -->"
CONTEXT_MARKER = "<!-- bt:context -->"
OUTPUT_MARKER = "<!-- bt:output -->"
NO_TOOLS = "No tools are available."
RECALL_LIMIT = 3
SKILL_NAMES = 30
RECALL_TURNS = 2

SUBSCRIPTIONS = {
	"claude": "You run on Claude through the owner's subscription.",
	"codex": "You run on Codex through the owner's ChatGPT subscription.",
}

# A turn on the Mac: the app offers the tools, and the server sends what it needs of the memories and skills.
MAC_TOOLS = "You can use the tools offered with this conversation, and no others."
MAC_MEMORIES = (
	"Your stored memories are on BT's server. Their titles arrive as turn context at the start, and those matching a "
	"request come with it; for any other, call memory_search before answering about it."
)
LIBRARY_OFF = "BT's tools are turned off on its server, so you can't look up or save memories, or open or draft skills."
MEMORY_TITLES = (
	"These memories are stored. Only the titles are shown below. Memories matching the latest request are attached to it "
	"as turn context; for any other, call memory_search before answering about it."
)

# How to write the reply. Only this part of SOUL.md's output contract depends on the surface.
VOICE_OUTPUT = """Your output is spoken aloud by a text-to-speech engine and mirrored into a live
transcript. Write for the ear.

Plain prose only. No markdown, no headers, no bullet points, no numbered lists,
no bold, no tables. If you must enumerate, do it in a sentence. For example:"Three options. First, cache the result. Second, batch the writes. Third, move it off the hot path."
Earlier replies may be formatted for a screen. Do not copy that format.

Write symbols and units the way they are spoken. "Eight gigabytes," not "8GB."
"Port eighty-eighty," not ":8080." "Roughly thirty percent," not "~30%."\
"""
TEXT_OUTPUT = """Your output is read on a screen. Write for the eye.

Match the format to the request. Use prose for an answer, and put lists and steps
on separate lines, starting with "- " or a number. When the Pilot asks for a list
or for detail, give all of it; the default length does not apply.

Put commands, paths and short code in backticks. Put code longer than one line on
its own lines, without a fence. No headers, bold or tables; not every screen shows
them. Write numbers, symbols and units the usual way: "8 GB," ":8080," "30%"."""

INBOX_OUTPUT = """You are texting with Pilot in Inbox: one conversation that never ends. Write like a text message: one to three short sentences, no lists or headings unless asked.

Older messages than the ones shown exist. Use search_inbox before you say you don't know or don't remember something.

Pilot never has to name a thread. Work out what a message is about from the newest messages, what it quotes, and the open requests.

A tool that changes something only asks Pilot, under your message. It doesn't happen until Pilot accepts. set_standing_instructions is the exception: use it when Pilot says what they do or don't want to hear about.

An open request was already asked. When Pilot's message says yes or no to one, call decide_request with its id instead of asking again. A bare yes or no answers your newest question."""
OUTPUTS = {"voice": VOICE_OUTPUT, "text": TEXT_OUTPUT, "inbox": INBOX_OUTPUT}

_SOUL: str | None = None


def _soul() -> str:
	global _SOUL
	if _SOUL is None:
		_SOUL = SOUL_PATH.read_text(encoding="utf-8")
	return _SOUL

def render_system_prompt(
	*,
	surface: str = "text",
	provider: str = "claude",
	tools: Sequence[str] | None = None,
	context: Sequence[str] | None = None,
) -> str:
	if tools is None:
		tools = _tool_lines()
	if context is None:
		context = situation(surface, provider)
	# Our own text goes in first, so a marker inside a memory title is never expanded.
	return (
		_soul()
		.replace(OUTPUT_MARKER, OUTPUTS[surface])
		.replace(TOOLS_MARKER, "\n".join(tools) or NO_TOOLS)
		.replace(CONTEXT_MARKER, "\n".join(context))
	)


# SOUL.md tells the model this section is authoritative
def _tool_lines() -> list[str]:
	if CONFIG.direct:
		return [MAC_TOOLS]
	if not CONFIG.tools_enabled:
		return []
	# Imported here so the personality stays importable without pipecat.
	from bt.tools.registry import manifest_lines

	return manifest_lines()

# Facts that hold for the whole session. Anything that changes per turn goes in turn_note,
# because a changed system prompt makes Ollama re-read the tool list and history.
def situation(surface: str, provider: str = "claude") -> list[str]:
	lines = [
		f"You are running on {platform.node()}, a {platform.system()} host.",
		f"Your model is {CONFIG.ollama_model} via Ollama."
		if CONFIG.local
		else SUBSCRIPTIONS[provider],
		"This turn is spoken aloud."
		if surface == "voice"
		else "This turn is delivered as text, not spoken.",
	]
	if CONFIG.operator_name:
		lines.append(f"Your operator is {CONFIG.operator_name}.")
	return lines + ([MAC_MEMORIES] if CONFIG.direct else _memory_lines())


# Per-turn facts and the memories matching the request, so reads need no tool call.
def turn_note(
	user_text: str, *, session_id: str | None = None, turns: int | None = None, context: str | None = None,
	surface: str = "text", memories: bool = True,
) -> str:
	now = datetime.now().astimezone()
	lines = [
		"Turn context, added by the system and not spoken by the Pilot.",
		f"The current date and time is {now.strftime('%H:%M on %A, %d %B %Y')}, timezone {now.tzname()}.",
	]
	if session_id:
		lines.append(f"Session {session_id}, turn {turns}." if turns else f"Session {session_id}.")
	if memories:
		lines += _recall_lines(user_text)
	# Here and not in the system prompt, which has to stay the same when a skill is synced.
	if CONFIG.tools_enabled:
		lines += _skill_lines(user_text, surface)
	if context:
		lines.append(f"App context: {context}")
	return " ".join(lines)


# What a turn on the Mac gets from this server's memories and skills, which its runtime can't read.
# Then the memory titles, which the system prompt lists here and each new provider session needs once.
def library_note(user_text: str, limit: int) -> tuple[str, str]:
	lines = _recall_lines(user_text) + (_skill_lines(user_text, "text") if CONFIG.tools_enabled else [LIBRARY_OFF])
	note = " ".join(lines)[:limit]
	return note, " ".join(_memory_lines(limit - len(note)))


def _recall_lines(user_text: str) -> list[str]:
	try:
		found = get_memory().search(user_text, limit=RECALL_LIMIT)
	except OSError:
		log.warning("could not search the memory directory")
		return []
	return ["Stored memories matching this request. " + recall(found)] if found else []


# Matching is by word, so when nothing matches the model gets the names to judge for itself.
def _skill_lines(user_text: str, surface: str) -> list[str]:
	shown = [s for s in get_skills().scan().skills if surface in s.surfaces]
	if found := fitting(user_text, shown):
		return ["Skills that may fit this request, for load_skill. " + " ".join(s.line for s in found)]
	names = [s.name for s in shown]
	more = " and more" if len(names) > SKILL_NAMES else ""
	return [f"Skills, for load_skill: {', '.join(names[:SKILL_NAMES])}{more}."] if names else []


# Short replies like "Yes." match no memory, so recall also searches the turn they answer.
def recent_user_text(messages: Sequence[Mapping]) -> str:
	texts = [m["content"] for m in messages if m.get("role") == "user" and isinstance(m.get("content"), str)]
	return " ".join(texts[-RECALL_TURNS:])


# The end of the latest user message is the only spot after the cached system prompt, tools and history.
def with_turn_note(messages: Sequence[Mapping], note: str) -> list[Mapping]:
	last = max((i for i, m in enumerate(messages) if m.get("role") == "user"), default=None)
	if last is None or not isinstance(messages[last].get("content"), str):
		return list(messages)
	return [
		{**m, "content": f"{m['content']}\n\n{note}"} if i == last else m
		for i, m in enumerate(messages)
	]


def _memory_lines(max_chars: int | None = None) -> list[str]:
	try:
		index = get_memory().index_lines(max_chars=None if max_chars is None else max_chars - len(MEMORY_TITLES) - 1)
	except OSError:
		log.warning("could not read the memory directory")
		return []
	if not index:
		return ["You have no stored memories yet."]
	return [MEMORY_TITLES, *index]


def __getattr__(name: str) -> str:
	if name == "SYSTEM_PROMPT":
		return render_system_prompt()
	raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
