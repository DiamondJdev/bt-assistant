"""Skills BT writes for the owner: a pitch of one action, which installs the skill once it's approved."""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
import time

from bt.action_runner import AGENT_SESSION, NotDone, Operation
from bt.config import get_config
from bt.skill_library import SkillError, get_skills
from bt.tools.registry import ToolContext
from bt.transcript import actions, pitches
from bt.transcript.actions import Action, Proposal
from bt.transcript.store import get_store

KIND = "install_skill"


REPLACED = "BT wrote a newer version."


async def propose(ctx: ToolContext, name: str, description: str, body: str) -> str:
	# An agent's calls wait for the owner under its own grant, which a draft of BT's doesn't check.
	if ctx.session_id == AGENT_SESSION:
		return "Outside agents can't draft skills. Ask BT in a conversation."

	def write() -> str:
		with get_store().transaction() as conn:
			return draft(conn, ctx.session_id, name, description, body)

	return await asyncio.to_thread(write)


def draft(conn: sqlite3.Connection, session_id: str, name: str, description: str, body: str) -> str:
	"""Call inside a transaction. Asks the owner to accept a skill, and returns what to tell the model.

	A draft written in answer to a pitch of BT's joins that pitch. An older draft of the same skill can't be accepted anymore.
	"""
	skills = get_skills()
	skills.render(name, description, body)
	source, existing = skills.revision(name), skills.get(name)
	arguments = {"name": name, "description": description, "body": body}
	intro = f"I drafted a skill, {name}. It does nothing until you accept it."
	if source != "absent":
		intro += f" It replaces the {name} skill you have now."
	if existing and len(existing.surfaces) == 1:  # a new version stays where the old one was used
		[arguments["surfaces"]] = existing.surfaces
		intro += f" Like that one, it's for {arguments['surfaces']} chats only."
	summary = f"{'Add' if source == 'absent' else 'Replace'} the skill {name}"
	proposal, now = Proposal(KIND, arguments, summary, source_revision=source), time.time()
	for old, in conn.execute(
		"SELECT id FROM actions WHERE kind = ? AND state IN ('proposed', 'failed') AND json_extract(arguments, '$.name') = ?", (KIND, name)
	).fetchall():
		actions.move(conn, old, "superseded", REPLACED)
	here = conn.execute(
		"SELECT (SELECT MAX(position) FROM actions WHERE pitch_id = p.id) FROM pitches p WHERE id = ? AND provider = 'bt'", (session_id,)
	).fetchone()
	if here:
		actions.insert_action(conn, session_id, here[0] + 1, proposal, now)
	else:
		text = f"{intro}\n\n{pitches.skill_text(arguments)}"
		actions.insert_pitch(conn, "bt", f"New skill: {name}", text, [proposal], now)
	return f"Drafted {name}. It's in {'this conversation' if here else 'Inbox'}, and stays off until the owner accepts it there."


async def _install(action: Action) -> str:
	name = action.arguments["name"]
	if action.source_revision == "absent" and get_skills().revision(name) != "absent":
		raise NotDone(f"You have a skill named {name} now, and this draft would replace it. Ask BT for a new version instead.")
	try:
		get_skills().install(**action.arguments)
	except SkillError as exc:
		raise NotDone(str(exc)) from exc
	return "BT can use it now."


# A skill that appeared since isn't offered again as a new one: the pitch never said it would be replaced. `_install` refuses.
async def _current(action: Action) -> str:
	return "absent" if action.source_revision == "absent" else get_skills().revision(action.arguments["name"])


async def _landed(action: Action) -> bool | None:
	now = get_skills().revision(action.arguments["name"])
	if now == hashlib.sha256(get_skills().render(**action.arguments).encode()).hexdigest():
		return True
	return False if now == action.source_revision else None


OPERATION = Operation(
	_install, lambda: None if get_config().tools_enabled else "BT's tools are turned off.", _current, _landed
)
