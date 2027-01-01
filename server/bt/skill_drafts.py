"""Skills BT writes for the owner, or suggests deleting: a pitch of one action, which happens once it's approved."""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
import time

from bt.action_runner import AGENT_SESSION, NotDone, Operation
from bt.config import get_config
from bt.skill_library import SkillError, get_skills
from bt.tools.registry import ToolContext
from bt.transcript import actions, inbox, pitches
from bt.transcript.actions import Action, Proposal
from bt.transcript.store import get_store

KIND = "install_skill"
DELETE = "delete_skill"

REPLACED = "BT wrote a newer version."
ASKED_AGAIN = "BT asked about this again."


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
	proposal = Proposal(KIND, arguments, summary, source_revision=source)
	here = ask(conn, session_id, proposal, f"New skill: {name}", f"{intro}\n\n{pitches.skill_text(arguments)}", REPLACED)
	return f"Drafted {name}. It's in {here}, and stays off until the owner accepts it there."


def ask(conn: sqlite3.Connection, session_id: str, proposal: Proposal, title: str, text: str, replaced: str) -> str:
	"""Puts the question to the owner, in place of an older one about the same name, and returns where it is."""
	now = time.time()
	for old, in conn.execute(
		"SELECT id FROM actions WHERE kind = ? AND state IN ('proposed', 'failed') AND json_extract(arguments, '$.name') = ? COLLATE NOCASE",
		(proposal.kind, proposal.arguments["name"]),
	).fetchall():
		actions.move(conn, old, "superseded", replaced)
	here = conn.execute(
		"SELECT (SELECT MAX(position) FROM actions WHERE pitch_id = p.id) FROM pitches p WHERE id = ? AND provider = 'bt'", (session_id,)
	).fetchone()
	if here:
		actions.insert_action(conn, session_id, here[0] + 1, proposal, now)
		inbox.carry(conn, session_id, inbox.post(conn, text))  # Inbox still shows the version before
		return "this conversation"
	# In an Inbox reply it's one of that job's own, so it shows under the reply.
	job_id = session_id if inbox.is_inbox_job(conn, session_id) else None
	actions.insert_pitch(conn, "bt", title, text, [proposal], now, job_id)
	# So the conversation that asked, or the one its job came from, hears what became of it.
	for asker, branch in conn.execute(
		"SELECT id, active_branch FROM sessions WHERE id = ?1 UNION ALL SELECT session_id, branch_id FROM jobs WHERE id = ?1", (session_id,)
	).fetchall():
		pitches.link(conn, asker, [{"id": proposal.id, "branch_id": branch}])
	return "Inbox"


async def _install(action: Action) -> str:
	name = action.arguments["name"]
	if action.source_revision == "absent" and get_skills().revision(name) != "absent":
		raise NotDone(f"You have a skill named {name} now, and this draft would replace it. Ask BT for a new version instead.")
	try:
		await asyncio.to_thread(get_skills().install, **action.arguments)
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
	_install, lambda: None if get_config().tools_enabled else "BT's tools are turned off.", _current, _landed, typed_yes=True
)


# -- deletions --


async def propose_deletion(ctx: ToolContext, name: str) -> str:
	if ctx.session_id == AGENT_SESSION:
		return "Outside agents can't ask to delete skills. Ask BT in a conversation."

	def write() -> str:
		with get_store().transaction() as conn:
			return draft_deletion(conn, ctx.session_id, name)

	return await asyncio.to_thread(write)


def draft_deletion(conn: sqlite3.Connection, session_id: str, name: str) -> str:
	"""Call inside a transaction. Asks the owner to accept deleting a skill, and returns what to tell the model."""
	skills = get_skills()
	try:
		skills.check_removable(name)
		source, files = skills.contents(name)
	except OSError as exc:
		raise SkillError("BT can't read all of that skill's folder.") from exc
	arguments = {"name": name, "files": files}
	proposal = Proposal(DELETE, arguments, f"Delete the skill {name}", source_revision=source)
	text = f"Delete the skill {name}? BT keeps it until you accept. Then its whole folder is deleted.\n\n{pitches.deletion_text(arguments)}"
	here = ask(conn, session_id, proposal, f"Delete a skill: {name}", text, ASKED_AGAIN)
	return f"Asked to delete {name}. It's in {here}, and the skill stays until the owner accepts there."


async def _delete(action: Action) -> str:
	name = action.arguments["name"]
	try:
		if (await asyncio.to_thread(get_skills().contents, name))[0] == "absent":
			return "It was already gone."
		if await asyncio.to_thread(get_skills().remove, name):
			return "BT can't use it anymore."
	except SkillError as exc:
		raise NotDone(str(exc)) from exc
	except OSError as exc:
		raise NotDone("BT can't change its skills folder.") from exc
	return "BT can't use it anymore, but some of its files couldn't be deleted. They're left in a hidden folder in the skills folder."


# One that is already gone needs no second question.
async def _deletion_source(action: Action) -> str:
	now = await _contents(action)
	return action.source_revision or now if now == "absent" else now


async def _deleted(action: Action) -> bool | None:
	now = await _contents(action)
	if now == "absent":
		return True
	return False if now == action.source_revision else None


async def _contents(action: Action) -> str:
	try:
		return (await asyncio.to_thread(get_skills().contents, action.arguments["name"]))[0]
	except OSError:
		return "unreadable"  # matches nothing, so BT asks again before it deletes anything


OPERATIONS = {
	KIND: OPERATION,
	DELETE: Operation(_delete, OPERATION.refusal, _deletion_source, _deleted),
}
