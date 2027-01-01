"""The tools for what BT does by itself. The Mac offers the same three (Runtime/ScheduleTools.swift)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from bt.tools.registry import Readback, ToolContext, tool

# bt.schedule_drafts is imported in the handlers because the Mac's runtime reads these tools and has no transcript.


async def _in_transaction(change: Callable[..., str], *args: Any, **named: Any) -> str:
	from bt.transcript.store import get_store

	def write() -> str:
		with get_store().transaction() as conn:
			return change(conn, *args, **named)

	return await asyncio.to_thread(write)


@tool(
	name="draft_schedule",
	description=(
		"Write a schedule for the Pilot to review: something you do by yourself at set times, such as looking at something and "
		"texting them only when it matters. It goes to their Inbox, and nothing runs until they accept it. A name that exists "
		"already proposes a change to that schedule, so give it in full again. The old version runs until the change is accepted. "
		"Give either at or every_minutes."
	),
	properties={
		"name": {"type": "string", "description": "A short name the Pilot will know it by, for example Morning mail."},
		"instruction": {"type": "string", "description": (
			"What to do each time, in full. Each run sees only this and the last messages in Inbox, and can use only BT's tools on "
			"its server: environment_report (free disk and memory, uptime), memories and skills. It can't run commands, read files "
			"or use the web."
		)},
		"posts_when": {"type": "string", "description": "What is worth a message in Inbox, for example: always, or only if a bill is due this week."},
		"at": {"type": "string", "description": "The time of day, as HH:MM on a 24-hour clock."},
		"days": {"type": "string", "description": "With at: every day, weekdays, weekends, or names such as mon, wed, fri. Every day if left out."},
		"every_minutes": {"type": "integer", "description": "Instead of at: minutes between runs, 15 or more."},
		"time_zone": {"type": "string", "description": "With at: a name such as America/Chicago. The Pilot's own if left out."},
	},
	required=("name", "instruction", "posts_when"),
	manifest=(
		"You can do something by yourself at set times: draft_schedule writes a schedule for the Pilot to accept in Inbox, "
		"list_schedules shows the ones there are, and set_schedule turns one on, pauses it or deletes it."
	),
	timeout_secs=5.0,
)
async def draft_schedule(ctx: ToolContext, name: str, instruction: str, posts_when: str, **timing: Any) -> str:
	from bt import schedule_drafts
	from bt.action_runner import AGENT_SESSION

	# An agent's calls wait for the owner under its own grant, which a draft of BT's doesn't check.
	if ctx.session_id == AGENT_SESSION:
		return "Outside agents can't draft schedules. Ask BT in a conversation."
	return await _in_transaction(schedule_drafts.draft, ctx.session_id, name, instruction, posts_when, **timing)


@tool(
	name="list_schedules",
	description="List what you do by yourself: each schedule's name, when it runs next, what it does, when it posts, and how its last run ended.",
	timeout_secs=5.0,
)
async def list_schedules(ctx: ToolContext) -> str:
	from bt import schedule_drafts

	return await _in_transaction(schedule_drafts.describe_all)


def _standing(ctx: ToolContext, args: Any) -> str:
	from bt import schedule_drafts

	return schedule_drafts.standing(args["name"])


def _standing_after(ctx: ToolContext, args: Any) -> str:
	from bt import schedule_drafts

	return schedule_drafts.standing_after(args["name"], args["state"])


@tool(
	name="set_schedule",
	description="Turn one of the schedules on, pause it or delete it, when the Pilot asks for that. A run that is already going isn't stopped.",
	properties={
		"name": {"type": "string", "description": "The schedule's name, as list_schedules gives it."},
		"state": {"type": "string", "enum": ["on", "paused", "deleted"], "description": "What it should be. Deleting can't be undone."},
	},
	required=("name", "state"),
	timeout_secs=5.0,
	needs_approval=True,
	readback=Readback(current=_standing, expected=_standing_after),
)
async def set_schedule(ctx: ToolContext, name: str, state: str) -> str:
	from bt import schedule_drafts

	return await _in_transaction(schedule_drafts.set_state, name, state)
