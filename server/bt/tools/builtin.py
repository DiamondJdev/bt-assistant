"""
The tools BT ships with.

This do not run shell command or arbitrary code due to the frequent
typos from voice input.
"""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

import httpx

from bt.config import CONFIG
from bt.library import MEMORY_TYPES, recall
from bt.skill_library import SkillError
from bt.tools.registry import Readback, ToolContext, ToolFailure, tool

log = logging.getLogger("bt.tools")

VOICE_SKILL_CHARS = 2000

# ------------------------------ enviroment processing ----------------------------------

# Only live machine state lives here. The time, host, OS, model and operator are
# injected into the system prompt every turn, so BT does not spend a round trip
# learning what it was told.
@tool(
	name="environment_report",
	description=(
		"Report the live state of the machine BT runs on: uptime, free memory, "
		"free disk, and the model BT runs on."
	),
	manifest="You can report the live state of the machine with environment_report.",
	timeout_secs=5.0,
)
async def environment_report(ctx: ToolContext) -> str:
	parts: list[str] = []

	uptime = _uptime()
	if uptime:
		parts.append(f"The system has been up {uptime}.")

	memory_gb = _available_memory_gb()
	if memory_gb is not None:
		parts.append(f"{memory_gb:.0f} gigabytes of memory are available.")

	try:
		parts.append(f"{shutil.disk_usage(Path.cwd()).free / 1024 ** 3:.0f} gigabytes of disk are free.")
	except OSError:
		log.warning("could not read disk usage")

	if not CONFIG.local:
		parts.append("BT runs on the owner's Claude and ChatGPT subscriptions.")
		return " ".join(parts)
	reachable = await _ollama_reachable()
	parts.append(
		f"The local model {CONFIG.ollama_model} is reachable."
		if reachable
		else f"The local model {CONFIG.ollama_model} is not reachable."
	)
	return " ".join(parts)


# /proc reads are file reads, not subprocesses, and they are absent off Linux.
def _uptime() -> str | None:
	try:
		seconds = int(float(Path("/proc/uptime").read_text().split()[0]))
	except (OSError, ValueError, IndexError):
		return None
	days, remainder = divmod(seconds, 86_400)
	hours, remainder = divmod(remainder, 3_600)
	if days:
		return f"{_plural(days, 'day')} and {_plural(hours, 'hour')}"
	return f"{_plural(hours, 'hour')} and {_plural(remainder // 60, 'minute')}"


def _plural(count: int, noun: str) -> str:
	return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _available_memory_gb() -> float | None:
	try:
		for line in Path("/proc/meminfo").read_text().splitlines():
			if line.startswith("MemAvailable:"):
				return int(line.split()[1]) / (1024 * 1024)
	except (OSError, ValueError, IndexError):
		return None
	return None


async def _ollama_reachable() -> bool:
	try:
		async with httpx.AsyncClient(timeout=2) as client:
			return (await client.get(CONFIG.ollama_url("/"))).status_code < 500
	except httpx.HTTPError:
		return False


# ---------------------------- memory skills ---------------------------------


@tool(
	name="memory_search",
	description=(
		"Search stored memories about the Pilot and the system. Returns each "
		"match with its full text, so answer from the result directly."
	),
	properties={"query": {"type": "string", "description": "Words to look for."}},
	required=("query",),
	manifest="You can search your stored memories with memory_search; it returns their full text.",
	timeout_secs=5.0,
)
async def memory_search(ctx: ToolContext, query: str) -> str:
	found = ctx.memory.search(query)
	if not found:
		return f"No stored memory matches {query}."
	return "Matching memories. " + recall(found)


@tool(
	name="memory_read",
	description="Read one stored memory in full, by the name memory_search reported.",
	properties={"name": {"type": "string", "description": "The memory's name."}},
	required=("name",),
	timeout_secs=5.0,
)
async def memory_read(ctx: ToolContext, name: str) -> str:
	memory = ctx.memory.read(name)
	if memory is None:
		return ToolFailure(f"There is no memory named {name}.")
	return f"{memory.description} {memory.body}".strip()


@tool(
	name="memory_write",
	description=(
		"Record a durable fact about the Pilot or the system so it survives this "
		"conversation. Writing to an existing name replaces it, so use the same "
		"name to correct a fact rather than inventing a new one."
	),
	properties={
		"name": {
			"type": "string",
			"description": "Short identifier in kebab case, for example operator-callsign.",
		},
		"description": {
			"type": "string",
			"description": "One sentence stating the fact. This is what search returns.",
		},
		"body": {
			"type": "string",
			"description": "The fact in full, with any context worth keeping.",
		},
		"type": {
			"type": "string",
			"enum": list(MEMORY_TYPES),
			"description": (
				"user for who the Pilot is, feedback for how they want you to work, "
				"project for ongoing work, reference for pointers to external resources."
			),
		},
	},
	required=("name", "description", "body"),
	manifest=(
		"You can record a durable fact with memory_write. Do this when the Pilot "
		"states something that should outlive this conversation."
	),
	timeout_secs=5.0,
	needs_approval=True,
	readback=Readback(
		current=lambda ctx, args: ctx.memory.revision(args["name"]),
		expected=lambda ctx, args: ctx.memory.expected_revision(
			args["name"], args["description"], args["body"], args.get("type", "user")
		),
	),
)
async def memory_write(
	ctx: ToolContext, name: str, description: str, body: str, type: str = "user"
) -> str:
	memory = ctx.memory.write(name, description, body, type)
	return f"Saved as {memory.name}."


# ---------------------------- skills skills (see what I did there) -------------------------------

@tool(
	name="load_skill",
	description=(
		"Open a skill and read its instructions in full. Call this before working "
		"through a task a skill covers. Without a name it lists every skill."
	),
	properties={
		"name": {"type": "string", "description": "The skill name as listed."},
		"file": {"type": "string", "description": "One of the skill's own text files, by the path its instructions give."},
	},
	manifest=(
		"You can open a skill with load_skill. Skills that may fit a request are named in its turn context; "
		"call load_skill without a name to list them all."
	),
	timeout_secs=3.0,
)
async def load_skill(ctx: ToolContext, name: str = "", file: str = "") -> str:
	shown = [s for s in ctx.skills.scan().skills if ctx.surface in s.surfaces]
	if not name:
		return "Available skills. " + " ".join(s.line for s in shown) if shown else "There are no skills."
	skill = next((s for s in shown if s.name == name), None)
	if skill is None:
		return ToolFailure(f"There is no skill named {name}. Available skills: {', '.join(s.name for s in shown) or 'none'}.")

	try:
		text = ctx.skills.read_file(skill, file) if file else skill.body
	except SkillError as exc:
		return ToolFailure(exc)
	if text in ctx.loaded_skills:
		return f"{file or name} is already loaded. Its text is above."
	ctx.loaded_skills.add(text)

	if ctx.surface == "voice":
		text = _truncate(text, VOICE_SKILL_CHARS)
	return f"{skill.limits}\n\n{text}" if skill.limits else text


@tool(
	name="draft_skill",
	description=(
		"Write a skill for the Pilot to review: instructions you can open later with load_skill. It goes to their "
		"Inbox and does nothing until they accept it. A name that exists already proposes a new version."
	),
	properties={
		"name": {"type": "string", "description": "Lowercase words joined by hyphens, for example lab-report."},
		"description": {"type": "string", "description": "What it does and when to use it. Skills are chosen by this."},
		"body": {"type": "string", "description": "The instructions in full, as Markdown."},
	},
	required=("name", "description", "body"),
	manifest="You can write a new skill for the Pilot to review with draft_skill, when they ask for one.",
	timeout_secs=5.0,
)
async def draft_skill(ctx: ToolContext, name: str, description: str, body: str) -> str:
	# Imported here because the Mac's runtime reads these tools and has no transcript.
	from bt import skill_drafts

	return await skill_drafts.propose(ctx, name, description, body)


@tool(
	name="propose_skill_deletion",
	description=(
		"Ask the Pilot to delete one of their skills, when they want one gone. It goes to their Inbox, and the skill "
		"stays until they accept there. Built-in skills can't be deleted."
	),
	properties={"name": {"type": "string", "description": "The skill's exact name."}},
	required=("name",),
	manifest="You can ask the Pilot to delete one of their skills with propose_skill_deletion, when they want one gone.",
	timeout_secs=5.0,
)
async def propose_skill_deletion(ctx: ToolContext, name: str) -> str:
	from bt import skill_drafts  # as above

	return await skill_drafts.propose_deletion(ctx, name)


def _truncate(text: str, limit: int) -> str:
	if len(text) <= limit:
		return text
	cut = text.rfind("\n\n", 0, limit)
	kept = text[:cut] if cut > 0 else text[:limit]
	return kept.rstrip() + "\n\nThe rest of this skill is not included in a spoken session."
