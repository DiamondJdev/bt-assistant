"""State changes an app asks for by name. Each happens once, however often it is sent.

The receipt commits with the change. A repeat gets the first receipt back, and a refusal leaves none.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from bt.transcript import actions, branches, changes, jobs
from bt.transcript.direct import DirectError
from bt.transcript.store import TranscriptStore


class CommandArgs(BaseModel):
	model_config = ConfigDict(strict=True, extra="forbid")


@dataclass(frozen=True)
class Command:
	args: type[CommandArgs]
	# Runs inside the transaction: change the database only, and raise DirectError to refuse.
	# Its result is the receipt. Anything outside the database happens after the commit.
	apply: Callable[[sqlite3.Connection, str, Any], dict[str, Any]]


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
	return actions.decide(conn, args.decision, [(each.action_id, each.revision) for each in args.actions])


class ForkConversation(CommandArgs):
	session_id: str
	branch_id: str
	turn_id: str  # the last one to copy


def _fork(conn: sqlite3.Connection, profile_id: str, args: ForkConversation) -> dict[str, Any]:
	target = branches.copy(conn, args.session_id, args.branch_id, args.turn_id)
	if target is None:
		raise DirectError("not_found", "That message isn't in this conversation.")
	changes.record(conn, "branch", changes.branch_key(target), branches.revision(conn, target, branches.MAIN_BRANCH))
	return {"session_id": target}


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


class CancelJob(CommandArgs):
	job_id: str
	revision: Annotated[int, Field(ge=1)]


def _cancel_job(conn: sqlite3.Connection, profile_id: str, args: CancelJob) -> dict[str, Any]:
	return jobs.cancel(conn, args.job_id, args.revision)


COMMANDS: dict[str, Command] = {
	"decide": Command(Decide, _decide),
	"fork_conversation": Command(ForkConversation, _fork),
	"delegate": Command(Delegate, _delegate),
	"cancel_job": Command(CancelJob, _cancel_job),
}


class Commands:
	def __init__(self, store: TranscriptStore, registry: Mapping[str, Command] = COMMANDS) -> None:
		self._store = store
		self._registry = registry

	def run(self, profile_id: str, request_id: str, name: str, args: dict[str, Any]) -> CommandReceipt:
		# Of the fields as sent, and checked before they are read: a repeat gets its receipt even if the
		# command has changed since.
		fingerprint = hashlib.sha256(json.dumps([name, args], sort_keys=True).encode()).hexdigest()
		with self._store.transaction() as conn:
			known = _find(conn, profile_id, request_id)
			if known:
				if known[1] != fingerprint:
					raise DirectError("conflict", "That request was already used for something else.")
				return known[0]
			command = self._registry.get(name)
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
		return known[0]


def _find(conn: sqlite3.Connection, profile_id: str, request_id: str) -> tuple[CommandReceipt, str] | None:
	row = conn.execute(
		"SELECT name, result, fingerprint FROM command_receipts WHERE profile_id = ? AND request_id = ?",
		(profile_id, request_id),
	).fetchone()
	return (CommandReceipt(request_id, row[0], json.loads(row[1])), row[2]) if row else None
