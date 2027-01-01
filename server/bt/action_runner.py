"""Runs the actions the owner approved, on this server, one at a time.

"running" is saved before the external call and the outcome after it. A call whose answer was lost is never
made again: BT looks it up at the destination, or leaves it for the owner.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from bt.config import get_config
from bt.transcript import actions
from bt.transcript.actions import Action
from bt.transcript.store import TranscriptStore

log = logging.getLogger("bt.actions")

AGENT_SESSION = "mcp-agent"
CALL_SECONDS = 60
UNCERTAIN = "BT lost track of this one and can't tell whether it happened. It won't try again."
UNKNOWN_KIND = "BT can't do this anymore."
TYPED_YES = ("memory_write",)  # see Operation.typed_yes


class NotDone(Exception):
	"""An operation raises this only when nothing happened. The message is for the owner."""


@dataclass(frozen=True)
class Operation:
	"""How this server does one kind of action."""

	# Makes the change and says what it did. Pass action.id as the idempotency key where the destination takes one.
	run: Callable[[Action], Awaitable[str]]
	# Why this can't run now under the current grants, or None.
	refusal: Callable[[], str | None] = lambda: None
	# What the proposal is based on, as it is now.
	source: Callable[[Action], Awaitable[str]] | None = None
	# Whether the change was made. None when the destination can't say, for example because the call may still land.
	lookup: Callable[[Action], Awaitable[bool | None]] | None = None
	# Whether the owner may approve it by typing in Inbox, where a model reads what they meant. Only what can be undone.
	typed_yes: bool = False


# Database calls here are not moved to a thread: nothing may cancel BT between an outcome and saving it.
class ActionRunner:
	def __init__(
		self, store: Callable[[], TranscriptStore], find: Callable[[str], Operation | None],
		find_for_job: Callable[[str], Operation | None] | None = None,
	) -> None:
		self._store = store
		self._find = find
		self._find_for_job = find_for_job or find
		self._task: asyncio.Task | None = None
		self._again = False
		# Uncertain actions still to be looked up. One whose lookup fails stays here for the next kick.
		self._unsettled: tuple[Action, ...] = ()

	def recover(self) -> None:
		"""Once, before the first kick of a process: whatever was running when the last one ended may have happened."""
		for action in actions.in_state(self._store(), "running"):
			self._move(action, "uncertain", UNCERTAIN)
		self._unsettled = tuple(actions.in_state(self._store(), "uncertain"))

	def kick(self) -> None:
		"""Call on the event loop after anything may have been approved."""
		self._again = True
		if self._task is None or self._task.done():
			self._task = asyncio.get_running_loop().create_task(self._drain())

	async def idle(self) -> None:
		if self._task:
			await self._task

	# An action cut off here stays "running", and the next start settles it.
	async def stop(self) -> None:
		if self._task:
			self._task.cancel()
			await asyncio.gather(self._task, return_exceptions=True)

	async def _drain(self) -> None:
		while self._again:
			self._again = False
			for action in self._unsettled:
				if await self._guarded(self._settle, action):
					self._unsettled = tuple(each for each in self._unsettled if each.id != action.id)
			for action in actions.in_state(self._store(), "approved"):
				await self._guarded(self._execute, action)

	# One action's trouble must not hold up the rest. It keeps its state: an approved one is tried again when
	# anything else changes or BT restarts.
	async def _guarded(self, step: Callable[[Action], Awaitable[None]], action: Action) -> bool:
		try:
			await step(action)
			return True
		except Exception as exc:
			log.warning("action left as it is id=%s error_type=%s", action.id, type(exc).__name__)
			return False

	def takes_typed_yes(self, kind: str, job_id: str | None) -> bool:
		operation = self._operation(kind, job_id)
		return operation is not None and operation.typed_yes

	def _operation(self, kind: str, job_id: str | None) -> Operation | None:
		return (self._find_for_job if job_id else self._find)(kind)

	async def _execute(self, action: Action) -> None:
		operation = self._operation(action.kind, action.job_id)
		if operation and operation.source and action.source_revision is not None:
			async with asyncio.timeout(CALL_SECONDS):
				now = await operation.source(action)
			if now != action.source_revision:
				return actions.supersede(self._store(), action, now)
		# Last, with nothing awaited before "running" is saved.
		refusal = operation.refusal() if operation else UNKNOWN_KIND
		if operation is None or refusal:
			return self._move(action, "cancelled", refusal)
		self._move(action, "running")
		try:
			async with asyncio.timeout(CALL_SECONDS):
				said = await operation.run(action)
		except NotDone as exc:
			return self._move(action, "failed", str(exc))
		except Exception as exc:
			log.warning("action uncertain id=%s kind=%s error_type=%s", action.id, action.kind, type(exc).__name__)
			self._move(action, "uncertain", UNCERTAIN)
			self._unsettled = (*self._unsettled, action)
			self._again = True
			return
		self._move(action, "succeeded", said)

	async def _settle(self, action: Action) -> None:
		if actions.get(self._store(), action.id) is None:
			return  # deleted with its conversation
		operation = self._operation(action.kind, action.job_id)
		if operation is None or operation.lookup is None:
			return
		async with asyncio.timeout(CALL_SECONDS):
			happened = await operation.lookup(action)
		if happened is not None:
			outcome = "BT lost the answer, then checked: it was done." if happened else "BT was cut off before this was done."
			self._move(action, "succeeded" if happened else "failed", outcome)

	def _move(self, action: Action, state: str, outcome: str | None = None) -> None:
		with self._store().transaction() as conn:
			actions.move(conn, action.id, state, outcome)
			actions.report(conn, action.pitch_id)


def tool_operation(kind: str, by_agent: bool = True) -> Operation | None:
	"""A call to one of BT's tools by an outside agent or by a job the owner delegated, or something BT drafted or asked to delete."""
	from bt import schedule_drafts, skill_drafts
	from bt.tools.registry import call_tool, check_required, default_context

	if kind in skill_drafts.OPERATIONS:
		return skill_drafts.OPERATIONS[kind]
	if kind == schedule_drafts.KIND:
		return schedule_drafts.OPERATION

	spec = _spec(kind)
	if spec is None or not spec.needs_approval:
		return None
	readback = spec.readback

	def refusal() -> str | None:
		config = get_config()
		if not config.tools_enabled:
			return "BT's tools are turned off."
		return None if config.mcp_token or not by_agent else "Agents no longer have access to BT."

	async def run(action: Action) -> str:
		context = default_context(AGENT_SESSION, "text")
		# Once the tool starts, no error proves that nothing happened. So refuse bad arguments here.
		try:
			check_required(spec, action.arguments)
			if readback:
				readback.expected(context, action.arguments)
		except ValueError as exc:
			raise NotDone(str(exc)) from exc
		except (TypeError, AttributeError) as exc:
			raise NotDone(f"The {'agent' if by_agent else 'job'} sent something {kind} can't use.") from exc
		return await call_tool(spec, context, action.arguments)

	async def source(action: Action) -> str:
		assert readback
		return readback.current(default_context(AGENT_SESSION, "text"), action.arguments)

	async def lookup(action: Action) -> bool | None:
		assert readback
		context = default_context(AGENT_SESSION, "text")
		now = readback.current(context, action.arguments)
		if now == readback.expected(context, action.arguments):
			return True
		# Untouched since the proposal means it didn't happen. Anything else may have replaced what it wrote.
		return False if now == action.source_revision else None

	return Operation(run, refusal, source if readback else None, lookup if readback else None, kind in TYPED_YES)


def _spec(kind: str):
	from bt.tools.registry import _REGISTRY, load_builtins

	# After a restart nothing else may have loaded the registry yet.
	load_builtins()
	return _REGISTRY.get(kind)


def source_of(kind: str, arguments: dict) -> str | None:
	"""What a call is based on when an agent asks for it. None when its tool can't say."""
	from bt.tools.registry import default_context

	spec = _spec(kind)
	if spec is None or spec.readback is None:
		return None
	try:
		return spec.readback.current(default_context(AGENT_SESSION, "text"), arguments)
	except (KeyError, TypeError, ValueError, AttributeError):
		return None  # these arguments are refused when the call runs
	except OSError:
		return "unreadable"  # matches nothing, so BT asks again before it changes anything
