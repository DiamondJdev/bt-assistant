"""Runs jobs on this server: what the owner delegated, apart from the conversations it came from, scheduled checks, and replies in Inbox.

transcript/jobs.py holds each job's state. Every change there, and everything a job can wait for, ends in kick(),
which takes each open job one step further. So a restart needs nothing but the first kick.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager, contextmanager, suppress
from functools import partial
from typing import Any

from bt import checks, inbox_reply
from bt.action_runner import ActionRunner, source_of
from bt.approvals import APPROVALS
from bt.config import get_config
from bt.llm import sessions, turns
from bt.llm.codex import CodexProvider
from bt.llm.codex_rpc import AppServer, default_argv
from bt.llm.handoff import Budget, actions_note, budget, handoff_preamble
from bt.llm.files import message_text
from bt.llm.provider import Conversation, Failure, File, Provider, TurnFailed, TurnInput, TurnIO
from bt.llm.status import STATUS, ProviderStatus
from bt.llm.tokens import TOKENS
from bt.llm.tool_catalog import CatalogTool, reader_tool, registry_tool, summarize
from bt.personality.system_prompt import render_system_prompt, turn_note
from bt.tools.registry import MissingArguments, ToolFailure, ToolSpec, check_required, default_context, specs
from bt.transcript import attachments, branches, inbox, jobs
from bt.transcript.actions import Proposal
from bt.transcript.direct import DirectError
from bt.transcript.inbox import INBOX
from bt.transcript.jobs import KINDS, Job
from bt.transcript.store import TranscriptStore, get_store

log = logging.getLogger("bt.jobs")

RETRY_SECS = 300.0  # until a job asks again whether a provider can run
ATTEMPT_SECS = 3600.0
MAC_AWAY = "Waiting for your Mac to connect."
LOCAL_ONLY = "BT is running only its local model, and a job needs Claude or Codex."
NO_TOOLS = "BT's tools are turned off."
BEHIND = "Waiting for another job to finish."
TOO_LONG = "It took longer than an hour, so BT stopped it."
LOST_TURN = "The message it was started from is gone."
BROKE = "{provider} stopped before it finished."
TROUBLE = "Something went wrong in BT itself."
FRAME = (
	"You are working on this in the background, apart from the conversation above. Pilot can't answer questions while "
	"you work and sees only your last answer, so make it complete. A tool that changes something only asks Pilot for "
	"approval. BT starts you again once Pilot has decided.\n\nThe job:"
)
BEFORE = "What you answered before Pilot decided:"
UNREADABLE = "Files in the conversation that you can't open here, because they're images or too large: {names}. Say so if the job needs one."


@asynccontextmanager
async def own_provider(key: str) -> AsyncIterator[Provider]:
	if key != "codex":
		yield sessions.SESSIONS.provider(key)
		return
	# The shared app-server can run commands, and those could read BT's whole database.
	server = AppServer(partial(default_argv, locked=True), locked=True)
	try:
		yield CodexProvider(server, server)
	finally:
		await server.close()


# Database calls here are not moved to a thread, as in action_runner.py.
class JobRunner:
	def __init__(
		self, store: Callable[[], TranscriptStore] = get_store, actions: ActionRunner = APPROVALS.actions,
		provider: Callable[[str], AbstractAsyncContextManager[Provider]] = own_provider,
		status: Callable[[str], Awaitable[ProviderStatus]] = STATUS.get,
	) -> None:
		self._store = store
		self._actions = actions
		self._provider = provider
		self._status = status
		self._tasks: dict[str, asyncio.Task] = {}
		self._again: set[str] = set()
		self._deadlines: dict[str, asyncio.Timeout] = {}  # attempts that can be stopped
		self._later: dict[str, asyncio.TimerHandle] = {}  # jobs that wait before they try a provider again
		self._macs: Counter[str] = Counter()
		self._stop_watching: Callable[[], None] | None = None

	# After Approvals.start(), which marks what the last process left running.
	def start(self) -> None:
		loop = asyncio.get_running_loop()
		# ponytail: one attempt at a time in each lane, so a long job holds up the others like it. Raise it if that hurts.
		self._lanes = {lane: asyncio.Semaphore(1) for lane in {kind.lane for kind in jobs.KINDS.values()}}

		def moved() -> None:  # on whichever thread wrote
			with suppress(RuntimeError):  # the loop closed
				loop.call_soon_threadsafe(self.kick)

		self._stop_watching = self._store().listen(moved)
		self.kick()

	# An attempt cut off here leaves its job "running", and the next start takes it up again.
	async def stop(self) -> None:
		if self._stop_watching:
			self._stop_watching()
			self._stop_watching = None
		for timer in self._later.values():
			timer.cancel()
		self._later.clear()
		tasks = list(self._tasks.values())
		for task in tasks:
			task.cancel()
		await asyncio.gather(*tasks, return_exceptions=True)

	@contextmanager
	def mac(self, profile_id: str) -> Iterator[None]:
		"""That Mac is available meanwhile."""
		self._macs[profile_id] += 1
		self.kick()
		try:
			yield
		finally:
			self._macs[profile_id] -= 1
			self.kick()

	def kick(self) -> None:
		"""Call on the event loop after anything a job may wait for has changed."""
		if self._stop_watching is None:
			return
		for job_id, deadline in list(self._deadlines.items()):
			if not deadline.expired() and self._is_stopped(job_id):
				self._deadlines.pop(job_id).reschedule(0)  # stops the attempt
		for job_id in jobs.open_ids(self._store()):
			self._again.add(job_id)
			if job_id not in self._tasks:
				self._tasks[job_id] = asyncio.get_running_loop().create_task(self._work(job_id))

	async def _work(self, job_id: str) -> None:
		try:
			while job_id in self._again:
				self._again.discard(job_id)
				try:
					await self._step(job_id)
				except Exception as exc:
					# One job's trouble must not hold up the rest.
					log.warning("job left as it is id=%s error_type=%s", job_id, type(exc).__name__)
					self._give_up(job_id)
					self._wait(job_id)
		finally:
			self._tasks.pop(job_id, None)

	# The messages after a reply wait for it, so it ends instead of trying again later.
	def _give_up(self, job_id: str) -> None:
		with suppress(Exception):
			if not KINDS[self._job(job_id).kind].waits_for_approval:
				self._end(job_id, "failed", TROUBLE)

	async def _step(self, job_id: str) -> None:
		store = self._store()
		if jobs.uncertain(store, job_id):
			await asyncio.shield(self._actions.idle())  # it may be looking that one up now
		with store.transaction() as conn:
			after = jobs.advance(conn, job_id)
		if after == "deliver":
			jobs.deliver(store, job_id)
		elif after == "run" and job_id not in self._later:
			await self._attempt(job_id)

	def _job(self, job_id: str) -> Job:
		with self._store().transaction() as conn:
			return jobs.find(conn, job_id)

	def _away(self, job: Job) -> bool:
		return job.mac_profile is not None and not self._macs[job.mac_profile]

	def _is_stopped(self, job_id: str) -> bool:
		try:
			return self._unwanted(self._job(job_id))
		except DirectError:
			return True  # deleted with its conversation

	def _unwanted(self, job: Job) -> bool:
		return bool(job.cancel_requested) or job.state not in jobs.OPEN or self._away(job)

	# What the job needs and hasn't got, checked before every attempt.
	def _missing(self, job: Job) -> str | None:
		config = get_config()
		if config.local:
			return LOCAL_ONLY
		if not config.tools_enabled:
			return NO_TOOLS
		return MAC_AWAY if self._away(job) else None

	def _wait(self, job_id: str) -> None:
		def again() -> None:
			self._later.pop(job_id, None)
			self.kick()

		if job_id not in self._later:
			self._later[job_id] = asyncio.get_running_loop().call_later(RETRY_SECS, again)

	async def _attempt(self, job_id: str) -> None:
		store, loop, job = self._store(), asyncio.get_running_loop(), self._job(job_id)
		lane = self._lanes[job.rules.lane]
		if missing := self._missing(job):
			return self._end(job_id, "paused", missing)
		try:
			async with asyncio.timeout(None) as deadline:
				self._deadlines[job_id] = deadline
				if lane.locked() and self._job(job_id).state != "queued":
					self._end(job_id, "paused", BEHIND)  # or it would still show what it waited for before
				async with lane:
					# It may have waited a long time for its turn.
					with store.transaction() as conn:
						ready = jobs.advance(conn, job_id) == "run"
					if ready:
						deadline.reschedule(loop.time() + ATTEMPT_SECS)
						await self._try_providers(job_id)
		except TimeoutError:
			if not deadline.expired():
				raise
			if job_id in self._deadlines:
				return self._end(job_id, "failed", TOO_LONG)
			self._again.add(job_id)  # kick() stopped it, and the next step says why
		finally:
			self._deadlines.pop(job_id, None)

	async def _try_providers(self, job_id: str) -> None:
		job = self._job(job_id)
		first, waits = job.provider, KINDS[job.kind].waits_for_approval
		failures: list[Failure] = []
		for key in sorted(turns.SWITCHABLE, key=lambda each: each != first):
			status = await self._status(key)
			if status.status != "ready":
				failures.append(Failure("auth", status.message or f"{key.capitalize()} isn't ready.", True))
				continue
			with self._store().transaction() as conn:
				job, seen = jobs.find(conn, job_id), jobs.actions_seen(conn, job_id)
				jobs.start(conn, job, key)
			try:
				answer = await self._run(self._job(job_id), key)
			except TurnFailed as exc:
				log.warning("job attempt failed id=%s provider=%s kind=%s", job_id, key, exc.failure.kind)
				if waits and self._seen(job_id) != seen:
					return  # what it asked for comes first, and then it gets another attempt
				failures.append(exc.failure if exc.failure.kind != "crashed" else Failure(
					"crashed", BROKE.format(provider=key.capitalize()), True
				))
				continue
			with self._store().transaction() as conn:
				job = jobs.find(conn, job_id)
				if not job.cancel_requested:
					jobs.move(conn, job, "settling", answer=answer, seen_actions=seen)
			return
		# One that ran and failed would do so again, at the cost of the owner's usage each time.
		broke = next((f for f in failures if f.kind not in turns.STICKY_KINDS), None)
		if broke:
			return self._end(job_id, "failed", broke.message)
		self._wait(job_id)
		self._end(job_id, "paused", f"{failures[0].message} BT tries again every few minutes.")

	def _seen(self, job_id: str) -> int:
		with self._store().transaction() as conn:
			return jobs.actions_seen(conn, job_id)

	# Stops short of the answer. An open question or a cancellation goes first, and the next step sees to it.
	def _end(self, job_id: str, state: str, why: str) -> None:
		with self._store().transaction() as conn:
			if jobs.advance(conn, job_id) != "run":
				return
			job = jobs.find(conn, job_id)
			if state == "failed":
				jobs.move(conn, job, state, outcome=why)
				return
			jobs.move(conn, job, state, why)
			if why != BEHIND:
				jobs.say_waiting(conn, jobs.find(conn, job_id), why)

	async def _delegated(self, job: Job, key: str) -> tuple[Conversation, TurnInput]:
		store = self._store()
		with store.transaction() as conn:
			at = branches.position(conn, job.session_id, job.branch_id, job.turn_id)
			known = jobs.known_actions(conn, job)
			attached = attachments.on_path(conn, job.session_id, job.branch_id, job.turn_id)
		if at is None:
			raise TurnFailed(Failure("other", LOST_TURN, False))
		tools = self._tools(job, at)
		prompt = render_system_prompt(surface="text", provider=key)
		conv = Conversation(job.id, None, tools=tools)
		text = "\n\n".join([FRAME, job.instruction, *([BEFORE, job.answer] if job.answer else [])])
		note = "\n\n".join(filter(None, [turn_note(job.instruction), actions_note(known)]))
		offered = json.dumps([[t.name, t.description, t.input_schema] for t in tools])

		def room_for(files: tuple[File, ...]) -> Budget:
			return budget(None, prompt, offered, message_text(TurnInput(text, note, [], files=files)))

		files, left = await asyncio.to_thread(self._files, attached, lambda files: room_for(files).fits)
		if left:
			note = f"{note}\n\n{UNREADABLE.format(names=', '.join(left))}"
		room = room_for(files)
		if not room.fits:
			raise TurnFailed(Failure("too_large", turns.TOO_LARGE.format(needed=room.needed, window=room.window), False))
		read = store.turns_upto(job.session_id, at, turns.PREAMBLE_TURNS, branch_id=job.branch_id)
		limit = min(job.rules.history_bytes, room.history_bytes)
		preamble = handoff_preamble(read, first=True, start=at - len(read) + 1, limit_bytes=limit)
		return conv, TurnInput(text, note, [], preamble=preamble, history_bytes=limit, files=files)

	async def _check(self, job: Job, key: str) -> tuple[Conversation, TurnInput]:
		store = self._store()
		with store.transaction() as conn:
			readable, open_now = branches.revision(conn, INBOX, job.branch_id), inbox.open_requests(conn)
		tools = (*self._tools(job, readable), self._counted(job.id, inbox_reply.search_tool(store)))
		note = "\n\n".join([turn_note(job.instruction), inbox_reply.requests_note(open_now), inbox_reply.standing_note()])
		text = f"{checks.FRAME}\n\n{job.instruction}"
		return inbox_reply.turn(store, job, text, note, checks.prompt(key), checks.MODELS[key], tools)

	async def _inbox(self, job: Job, key: str) -> tuple[Conversation, TurnInput]:
		store = self._store()
		asked, later = inbox_reply.messages(store, job), inbox_reply.waiting(store, job)
		with store.transaction() as conn:
			readable = branches.position(conn, INBOX, job.branch_id, later[0].id) - 1 if later else branches.revision(conn, INBOX, job.branch_id)
		search = inbox_reply.search_tool(store, {turn.id for turn in (*asked, *later)})
		tools = (*self._tools(job, readable), self._counted(job.id, search), *self._reply_tools(job))
		return inbox_reply.brief(store, job, key, asked, later, tools)

	# Only the owner's own message may decide something or change what they want to hear.
	def _reply_tools(self, job: Job) -> tuple[CatalogTool, ...]:
		if job.kind != "reply":
			return ()
		with self._store().transaction() as conn:
			decided = jobs.decided(conn, job.id)
		# One attempt decides, or a bare "yes" would fall through to the next request after a crash.
		decide = () if decided else (inbox_reply.decide_tool(self._store(), job.id, self._actions.takes_typed_yes),)
		return (*decide, self._counted(job.id, inbox_reply.standing_tool()))

	# One turn in a session of its own.
	async def _run(self, job: Job, key: str) -> str:
		conv, turn = await {"check": self._check, "reply": self._inbox, "delegated": self._delegated}[job.kind](job, key)
		io = TurnIO()
		turns.LIVE[job.id] = (conv, io)  # before the session opens: Codex asks /mcp for its tools then
		try:
			async with self._provider(key) as provider:
				try:
					session = await provider.open_session(conv, None)
				except Exception as exc:
					raise TurnFailed(Failure("crashed", type(exc).__name__, True)) from exc
				try:
					jobs.counted(self._store(), job.id)
					result = await turns.run_turn(session, key, turn, io, None)
					return result.final if job.kind == "check" else result.text
				finally:
					with suppress(Exception):
						await session.close()
		finally:
			TOKENS.revoke(job.id)  # first, or /mcp would offer its holder the ordinary tools
			turns.LIVE.pop(job.id, None)

	def _files(
		self, attached: tuple[dict[str, Any], ...], fits: Callable[[tuple[File, ...]], bool]
	) -> tuple[tuple[File, ...], list[str]]:
		"""The text files that fit, newest first when they don't all, and the names of the rest."""
		files: tuple[File, ...] = ()
		left: list[str] = []
		for each in reversed(attached):
			# ponytail: no images, because a job uses the CLI's own default model and nothing says what that takes.
			if each["media_type"].startswith("text/"):
				with suppress(OSError):
					more = (File(each["name"], each["media_type"], attachments.path(self._store(), each).read_bytes()), *files)
					if fits(more):
						files = more
						continue
			left.insert(0, each["name"])
		return files, left

	def _tools(self, job: Job, at: int) -> tuple[CatalogTool, ...]:
		store, ctx = self._store(), default_context(job.id, "text")
		offered = [self._asking(job.id, s) if s.needs_approval else self._counted(job.id, registry_tool(s, ctx)) for s in specs()]
		return (*offered, self._counted(job.id, reader_tool(job.session_id, job.branch_id, at, store)))

	def _counted(self, job_id: str, tool: CatalogTool) -> CatalogTool:
		async def run(args: dict[str, Any]) -> str:
			step = await asyncio.to_thread(jobs.used, self._store(), job_id, tool.name)
			said = await tool.run(args)
			await asyncio.to_thread(jobs.ended, self._store(), job_id, step, not isinstance(said, ToolFailure))
			return said

		return CatalogTool(tool.name, tool.description, tool.input_schema, False, run, tool.required)

	def _asking(self, job_id: str, spec: ToolSpec) -> CatalogTool:
		async def run(args: dict[str, Any]) -> str:
			try:
				check_required(spec, args)
			except MissingArguments as exc:
				return ToolFailure(exc)
			source = await asyncio.to_thread(source_of, spec.name, args)
			call = Proposal(spec.name, args, summarize(spec.name, args, spec.required), source_revision=source)
			return await asyncio.to_thread(jobs.propose, self._store(), job_id, call)

		schema = {"type": "object", "properties": spec.properties, "required": list(spec.required)}
		return CatalogTool(spec.name, spec.description, schema, True, run, spec.required)


JOBS = JobRunner(lambda: get_store())
