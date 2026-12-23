"""Skills BT writes for the owner: a pitch of one action, which installs the skill once it's approved."""

from __future__ import annotations

import asyncio
import hashlib

from bt.action_runner import AGENT_SESSION, NotDone, Operation
from bt.config import get_config
from bt.skill_library import SkillError, get_skills
from bt.tools.registry import ToolContext
from bt.transcript import actions
from bt.transcript.actions import Action, Proposal
from bt.transcript.store import get_store

KIND = "install_skill"


async def propose(ctx: ToolContext, name: str, description: str, body: str) -> str:
	# An agent's calls wait for the owner under its own grant, which a draft of BT's doesn't check.
	if ctx.session_id == AGENT_SESSION:
		return "Outside agents can't draft skills. Ask BT in a conversation."
	skills = get_skills()
	skills.render(name, description, body)
	source = await asyncio.to_thread(skills.revision, name)
	intro = f"I drafted a skill, {name}. It does nothing until you accept it."
	if source != "absent":
		intro += f" It replaces the {name} skill you have now."
	arguments = {"name": name, "description": description, "body": body}
	existing = await asyncio.to_thread(skills.get, name)
	if existing and len(existing.surfaces) == 1:  # a new version stays where the old one was used
		[arguments["surfaces"]] = existing.surfaces
		intro += f" Like that one, it's for {arguments['surfaces']} chats only."
	text = f"{intro}\n\nWhen to use it: {description}\n\n{body}"
	draft = Proposal(KIND, arguments, f"Add the skill {name}", source_revision=source)
	await asyncio.to_thread(actions.propose, get_store(), "bt", f"New skill: {name}", text, [draft])
	return f"Drafted {name}. It's in Inbox, and stays off until the owner accepts it there."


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
