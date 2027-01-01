"""State changes an app asks for by name. Each happens once, however often it is sent.

The receipt commits with the change. A repeat gets the first receipt back, and a refusal leaves none.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from bt import schedule_drafts, skill_drafts
from bt.config import get_config
from bt.transcript import actions, branches, changes, deletions, jobs, memory_edits, titles
from bt.transcript.direct import DirectError, not_inbox
from bt.transcript.store import TranscriptStore


class CommandArgs(BaseModel):
	model_config = ConfigDict(strict=True, extra="forbid")


@dataclass(frozen=True)
class Command:
	args: type[CommandArgs]
	# Runs inside the transaction: change the database only, and raise DirectError to refuse.
	# Its result is the receipt. Anything outside the database happens after the commit.
	apply: Callable[[sqlite3.Connection, str, Any], dict[str, Any]]
	# Held around the transaction, repeats included. What it does on the way out comes after the commit.
	around: Callable[[TranscriptStore], AbstractContextManager[None]] = lambda store: nullcontext()
	# Raises DirectError while what a receipt promises outside the database hasn't happened.
	confirm: Callable[[TranscriptStore, dict[str, Any]], None] = lambda store, result: None


@dataclass(frozen=True)
class CommandReceipt:
	request_id: str
	name: str
	result: dict[str, Any]


class SeenAction(CommandArgs):
	action_id: Annotated[str, Field(min_length=1, max_length=128)]
	revision: Annotated[int, Field(ge=1)]


class Decide(CommandArgs):
	decision: actions.Verdict
	actions: Annotated[list[SeenAction], Field(min_length=1, max_length=200)]

	@field_validator("actions")
	@classmethod
	def _once_each(cls, seen: list[SeenAction]) -> list[SeenAction]:
		if len({each.action_id for each in seen}) != len(seen):
			raise ValueError("Name each action once")
		return seen


def _decide(conn: sqlite3.Connection, profile_id: str, args: Decide) -> dict[str, Any]:
	return actions.press(conn, args.decision, [(each.action_id, each.revision) for each in args.actions])


class ForkConversation(CommandArgs):
	session_id: str
	branch_id: str
	turn_id: str  # the last one to copy


def _fork(conn: sqlite3.Connection, profile_id: str, args: ForkConversation) -> dict[str, Any]:
	not_inbox(args.session_id)
	target = branches.copy(conn, args.session_id, args.branch_id, args.turn_id)
	if target is None:
		raise DirectError("not_found", "That message isn't in this conversation.")
	changes.record(conn, "branch", changes.branch_key(target), branches.revision(conn, target, branches.MAIN_BRANCH))
	return {"session_id": target}


class DeleteConversation(CommandArgs):
	session_id: Annotated[str, Field(min_length=1, max_length=128)]


def _delete_conversation(conn: sqlite3.Connection, profile_id: str, args: DeleteConversation) -> dict[str, Any]:
	deletions.erase(conn, args.session_id)
	return {"session_id": args.session_id}


class RenameConversation(CommandArgs):
	session_id: Annotated[str, Field(min_length=1, max_length=128)]
	title: Annotated[str, Field(min_length=1, max_length=titles.LONGEST)]

	@field_validator("title", mode="before")
	@classmethod
	def _on_one_line(cls, title: Any) -> Any:
		return " ".join(title.split()) if isinstance(title, str) else title


def _rename_conversation(conn: sqlite3.Connection, profile_id: str, args: RenameConversation) -> dict[str, Any]:
	if not titles.set_title(conn, args.session_id, args.title):
		raise DirectError("not_found", "BT doesn't have that conversation.")
	return {"session_id": args.session_id, "title": args.title}


class Delegate(CommandArgs):
	session_id: str  # empty to open a conversation with the instruction as its first message
	branch_id: str
	turn_id: str  # the last message the job may read; empty with a new conversation
	instruction: Annotated[str, Field(min_length=1, max_length=16_000, pattern=r"\S")]
	provider: Literal["claude", "codex"]
	needs_mac: bool = False  # the Mac that asks


def _delegate(conn: sqlite3.Connection, profile_id: str, args: Delegate) -> dict[str, Any]:
	return jobs.delegate(
		conn, args.session_id, args.branch_id, args.turn_id, args.instruction, args.provider,
		profile_id if args.needs_mac else None,
	)


class InboxSend(CommandArgs):
	text: Annotated[str, Field(min_length=1, max_length=16_000, pattern=r"\S")]
	quoted_turn_id: str | None  # the message it answers
	seen_turn_id: str | None  # the last one the app was showing


def _inbox_send(conn: sqlite3.Connection, profile_id: str, args: InboxSend) -> dict[str, Any]:
	return jobs.send(conn, args.text, args.quoted_turn_id, args.seen_turn_id)


class CancelJob(CommandArgs):
	job_id: str
	revision: Annotated[int, Field(ge=1)]


def _cancel_job(conn: sqlite3.Connection, profile_id: str, args: CancelJob) -> dict[str, Any]:
	return jobs.cancel(conn, args.job_id, args.revision)


class DeleteMemory(CommandArgs):
	memory_id: Annotated[str, Field(min_length=1, max_length=255)]
	revision: Annotated[str, Field(min_length=1, max_length=128)]


class CorrectMemory(DeleteMemory):
	description: Annotated[str, Field(max_length=2_000)]
	body: Annotated[str, Field(max_length=100_000)]

	@field_validator("description")
	@classmethod
	def _says_something(cls, description: str) -> str:
		if not description.strip():
			raise ValueError("A memory needs a description")
		return description


def _delete_memory(conn: sqlite3.Connection, profile_id: str, args: DeleteMemory) -> dict[str, Any]:
	return memory_edits.plan(conn, args.memory_id, args.revision, None)


def _correct_memory(conn: sqlite3.Connection, profile_id: str, args: CorrectMemory) -> dict[str, Any]:
	return memory_edits.plan(conn, args.memory_id, args.revision, (args.description, args.body))


class SaveMemory(CommandArgs):
	name: str
	description: str
	body: str
	type: str = "user"


def _require_tools() -> None:
	if not get_config().tools_enabled:
		raise DirectError("invalid", "BT's tools are turned off.")


def _save_memory(conn: sqlite3.Connection, profile_id: str, args: SaveMemory) -> dict[str, Any]:
	_require_tools()
	return memory_edits.save(conn, args.name, args.description, args.body, args.type)


class DraftSkill(CommandArgs):
	session_id: str  # the conversation BT drafts in
	name: str
	description: str
	body: str


def _draft_skill(conn: sqlite3.Connection, profile_id: str, args: DraftSkill) -> dict[str, Any]:
	return _propose(conn, args.session_id, lambda: skill_drafts.draft(conn, args.session_id, args.name, args.description, args.body))


class ProposeSkillDeletion(CommandArgs):
	session_id: str  # the conversation BT asks in
	name: str


def _propose_skill_deletion(conn: sqlite3.Connection, profile_id: str, args: ProposeSkillDeletion) -> dict[str, Any]:
	return _propose(conn, args.session_id, lambda: skill_drafts.draft_deletion(conn, args.session_id, args.name))


class DraftSchedule(CommandArgs):
	session_id: str  # the conversation BT drafts in
	name: str
	instruction: str
	posts_when: str
	at: str = ""
	days: str = ""
	every_minutes: int = 0
	time_zone: str = ""


def _draft_schedule(conn: sqlite3.Connection, profile_id: str, args: DraftSchedule) -> dict[str, Any]:
	return _propose(conn, args.session_id, lambda: schedule_drafts.draft(conn, **args.model_dump()))


class SetSchedule(CommandArgs):
	name: str
	state: str


def _set_schedule(conn: sqlite3.Connection, profile_id: str, args: SetSchedule) -> dict[str, Any]:
	_require_tools()
	return _said(lambda: schedule_drafts.set_state(conn, args.name, args.state))


def _propose(conn: sqlite3.Connection, session_id: str, propose: Callable[[], str]) -> dict[str, Any]:
	if conn.execute("SELECT 1 FROM sessions WHERE id = ?", (session_id,)).fetchone() is None:
		raise DirectError("not_found", "BT doesn't have that conversation.")
	_require_tools()
	return _said(propose)


def _said(change: Callable[[], str]) -> dict[str, Any]:
	try:
		return {"message": change()}
	except ValueError as exc:
		raise DirectError("invalid", str(exc)) from exc


COMMANDS: dict[str, Command] = {
	"decide": Command(Decide, _decide),
	"fork_conversation": Command(ForkConversation, _fork),
	"delete_conversation": Command(DeleteConversation, _delete_conversation, deletions.sweeping),
	"rename_conversation": Command(RenameConversation, _rename_conversation),
	"delegate": Command(Delegate, _delegate),
	"draft_skill": Command(DraftSkill, _draft_skill),
	"propose_skill_deletion": Command(ProposeSkillDeletion, _propose_skill_deletion),
	"draft_schedule": Command(DraftSchedule, _draft_schedule),
	"set_schedule": Command(SetSchedule, _set_schedule),
	"cancel_job": Command(CancelJob, _cancel_job),
	"inbox_send": Command(InboxSend, _inbox_send),
	"save_memory": Command(SaveMemory, _save_memory, memory_edits.settling, memory_edits.confirm),
	"correct_memory": Command(CorrectMemory, _correct_memory, memory_edits.settling, memory_edits.confirm),
	"delete_memory": Command(DeleteMemory, _delete_memory, memory_edits.settling, memory_edits.confirm),
}


class Commands:
	def __init__(self, store: TranscriptStore, registry: Mapping[str, Command] = COMMANDS) -> None:
		self._store = store
		self._registry = registry

	def run(self, profile_id: str, request_id: str, name: str, args: dict[str, Any]) -> CommandReceipt:
		# Of the fields as sent, and checked before they are read: a repeat gets its receipt even if the
		# command has changed since.
		fingerprint = hashlib.sha256(json.dumps([name, args], sort_keys=True).encode()).hexdigest()
		command = self._registry.get(name)
		with command.around(self._store) if command else nullcontext():
			receipt = self._once(command, profile_id, request_id, name, args, fingerprint)
		if command:
			command.confirm(self._store, receipt.result)
		return receipt

	def _once(
		self, command: Command | None, profile_id: str, request_id: str, name: str, args: dict[str, Any], fingerprint: str
	) -> CommandReceipt:
		with self._store.transaction() as conn:
			known = _find(conn, profile_id, request_id)
			if known:
				if known[1] != fingerprint:
					raise DirectError("conflict", "That request was already used for something else.")
				return known[0]
			if command is None:
				raise DirectError("invalid", "BT doesn't know that command.")
			parsed = command.args.model_validate(args)
			receipt = CommandReceipt(request_id, name, command.apply(conn, profile_id, parsed))
			conn.execute(
				"""INSERT INTO command_receipts (profile_id, request_id, name, fingerprint, result, created_at)
					VALUES (?, ?, ?, ?, ?, ?)""",
				(profile_id, request_id, name, fingerprint, json.dumps(receipt.result), time.time()),
			)
			return receipt

	def receipt(self, profile_id: str, request_id: str) -> CommandReceipt:
		with self._store.transaction() as conn:
			known = _find(conn, profile_id, request_id)
		if known is None:
			raise DirectError("not_found", "No such command.")
		command = self._registry.get(known[0].name)
		if command:
			with command.around(self._store):
				pass
			command.confirm(self._store, known[0].result)
		return known[0]


def _find(conn: sqlite3.Connection, profile_id: str, request_id: str) -> tuple[CommandReceipt, str] | None:
	row = conn.execute(
		"SELECT name, result, fingerprint FROM command_receipts WHERE profile_id = ? AND request_id = ?",
		(profile_id, request_id),
	).fetchone()
	return (CommandReceipt(request_id, row[0], json.loads(row[1])), row[2]) if row else None
