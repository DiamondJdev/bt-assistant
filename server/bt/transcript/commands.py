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
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from bt.transcript import actions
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


# The commands apps may send. Phase 2's tasks add theirs here.
COMMANDS: dict[str, Command] = {"decide": Command(Decide, _decide)}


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
