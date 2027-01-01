"""Text chat through the owner's ChatGPT subscription, via one long-lived `codex app-server`."""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import suppress
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, Literal

from bt.approvals import APPROVALS, Answer
from bt.config import get_config
from bt.llm.capabilities import Controls, Model, Observed, Reading, number
from bt.llm.codex_rpc import APP_SERVER, FILES_SERVER, AppServer, AppServerGone, NotHandled, RpcError
from bt.llm.file_access import CODEX_MODES, codex_allows, codex_ask, codex_rule
from bt.llm.files import message_text
from bt.llm.provider import (
	ContextUse,
	Conversation,
	Declined,
	EventStream,
	Failure,
	FileAccess,
	FileStep,
	Reasoning,
	TextDelta,
	ToolItem,
	TurnEnd,
	TurnInput,
	TurnIO,
)
from bt.llm.status import STATUS, ProviderStatus
from bt.llm.telemetry import CallMetrics
from bt.llm.tool_catalog import summarize
from bt.llm.tokens import TOKENS
from bt.personality.system_prompt import render_system_prompt
from bt.skill_library import get_skills

log = logging.getLogger("bt.llm")

USAGE_LIMIT = "Codex's usage limit was reached."
AUTH_FAILED = "Codex rejected the sign-in."
OTHER_ERROR = "Codex returned an error."
# How long close() waits for thread/closed, so a resume right after loads the thread with the new token.
CLOSE_WAIT_SECS = 5.0
USAGE_READ_SECS = 10.0
MODEL_LIST_SECS = 30.0
_LIMIT_CODES = ("usageLimitExceeded", "rateLimitExceeded")
STEER_SECONDS = 10.0  # without a limit of its own, a late answer would end the turn
_FILE_ITEMS = {"commandExecution": "command", "fileChange": "edit"}
# BT's decisions in Codex's wording. Codex keeps its own scoped "for this session" grants.
_DECISIONS = {"accept": "accept", "accept_for_session": "acceptForSession", "decline": "decline", "cancel": "cancel"}
_APPROVALS = {
	"item/commandExecution/requestApproval": ("codex_command", "command", ("command", "cwd")),
	"item/fileChange/requestApproval": ("codex_file_change", "file change", ("reason", "grantRoot")),
}


# tool_server: the address and bearer token of BT's tools, or None for a thread without any.
def thread_config(tool_server: tuple[str, str] | None) -> dict:
	if tool_server is None:
		return {"web_search": "disabled"}
	url, token = tool_server
	return {
		"mcp_servers": {
			"bt": {
				"url": url,
				"http_headers": {"Authorization": f"Bearer {token}"},
				"default_tools_approval_mode": "approve",
			},
		},
		"web_search": "disabled",
	}


def files_config(config: dict) -> dict:
	return config | {"project_doc_max_bytes": 0}  # a folder's AGENTS.md is a file to read, not BT's instructions


def _http_status(info: Any) -> int | None:
	if isinstance(info, dict):
		for inner in info.values():
			if isinstance(inner, dict) and isinstance(inner.get("httpStatusCode"), int):
				return inner["httpStatusCode"]
	return None


# Codex's own error text never leaves here: it can quote the conversation.
def failure_from(error: dict | None, reset_at: float | None) -> Failure:
	info = (error or {}).get("codexErrorInfo")
	if info in _LIMIT_CODES or _http_status(info) == 429:
		return Failure("usage_limit", USAGE_LIMIT, True, reset_at)
	if info == "unauthorized":
		return Failure("auth", AUTH_FAILED, False)
	return Failure("other", OTHER_ERROR, True)


def usage_readings(limit_id: str | None, snapshot: dict, source: Literal["account", "session"], checked_at: float) -> list[Reading]:
	"""The windows one limit reported. An update can leave either out."""
	windows = {name: snapshot.get(name) for name in ("primary", "secondary")}
	return [
		Reading(
			limit_id or "codex", name, int(minutes) if (minutes := number(w.get("windowDurationMins"))) else None,
			number(w.get("usedPercent")), number(w.get("resetsAt")), source, checked_at,
		)
		for name, w in windows.items() if isinstance(w, dict)
	]


class CodexSession:
	def __init__(self, provider: CodexProvider, thread_id: str, conv: Conversation, running: str | None = None, server: AppServer | None = None):
		self._running = running  # the model Codex said the thread uses
		self.native_ref: str | None = thread_id
		self._session_id = conv.session_id
		self._asks = conv.tools is None and not get_config().direct
		self._model = conv.model or provider.model
		self._effort = conv.effort
		self.dead = False
		self.io = TurnIO()
		self._provider = provider
		self._server = server or provider.server
		self._files: FileAccess | None = conv.files
		self._rules = conv.files.rules if conv.files else ()
		self._asked: set[str] = set()  # items BT answered for
		self._changes: dict[str, dict] = {}  # file changes Codex has announced, by item
		self._thread = thread_id
		self._events = EventStream()
		self._in_turn = False
		self._closed = asyncio.Event()
		self._tasks: set[asyncio.Task] = set()
		self._context: ContextUse | None = None
		self._begin_turn_state()

	def _begin_turn_state(self) -> None:
		self._turn_id: str | None = None
		self._interrupt_wanted = False
		self._interrupt_sent = False
		self._error: dict | None = None
		self._offsets: dict[str, int] = {}
		self._call: CallMetrics | None = None
		# Usage that arrived before the turn id was known, by turn id.
		self._early_usage: dict[str, dict] = {}

	def events(self) -> EventStream:
		return self._events

	async def start_turn(self, turn: TurnInput, io: TurnIO) -> None:
		# The last turn never ended; a late turn/completed could end this one.
		desync = self._in_turn
		self.dead = self.dead or desync
		self._begin_turn_state()
		self._sign_in = STATUS.sign_ins
		self._was_rejected = "codex" in STATUS.rejected
		self.io = io
		self._in_turn = True
		if io.telemetry:
			self._call = io.telemetry.start_call(SimpleNamespace(key="codex", model=self._model))
		if self.dead:
			self._end(TurnEnd("failed", Failure("crashed", "SessionDesync" if desync else "SessionDead", True)), "error")
			return
		# Text only: no image has been tried on Codex, so its models have no figure for one and never get one.
		try:
			result = await self._server.request("turn/start", {
				"threadId": self._thread,
				"input": [{"type": "text", "text": message_text(turn), "text_elements": []}],
				**({"effort": self._effort} if self._effort else {}),
			})
		except AppServerGone:
			self.dead = True
			if self._in_turn:
				self._end(TurnEnd("failed", Failure("crashed", "AppServerGone", True)), "error")
			return
		except RpcError as exc:
			log.warning("codex turn/start refused code=%s", exc.code)
			if self._in_turn:
				self._end(TurnEnd("failed", Failure("other", OTHER_ERROR, True)), "error")
			return
		turn_id = (result.get("turn") or {}).get("id")
		if turn_id and self._in_turn:
			self._adopt(turn_id)

	# The id comes from turn/started or the turn/start reply, whichever arrives first.
	def _adopt(self, turn_id: str) -> None:
		if self._turn_id is not None:
			return
		self._turn_id = turn_id
		early = self._early_usage.pop(turn_id, None)
		if early is not None:
			self._usage(early)
		if self._interrupt_wanted:
			self._spawn(self._send_interrupt())

	async def interrupt(self) -> None:
		if not self._in_turn:
			return
		self._interrupt_wanted = True
		if self._turn_id is not None:
			await self._send_interrupt()

	async def _send_interrupt(self) -> None:
		if self._interrupt_sent or self._turn_id is None or not self._in_turn:
			return
		self._interrupt_sent = True
		try:
			await self._server.request("turn/interrupt", {"threadId": self._thread, "turnId": self._turn_id})
		except (AppServerGone, RpcError) as exc:
			log.warning("codex interrupt failed error_type=%s", type(exc).__name__)

	async def close(self) -> None:
		if not self.dead:
			try:
				await self._server.request("thread/unsubscribe", {"threadId": self._thread}, CLOSE_WAIT_SECS)
				with suppress(TimeoutError):
					await asyncio.wait_for(self._closed.wait(), CLOSE_WAIT_SECS)
			except (AppServerGone, RpcError, TimeoutError) as exc:
				log.warning("codex unsubscribe failed error_type=%s", type(exc).__name__)
		self._server.detach(self._thread, self)
		for task in list(self._tasks):
			task.cancel()

	# -- ThreadSink --

	def on_notification(self, method: str, params: dict) -> None:
		if method == "thread/closed":
			self._closed.set()
			return
		if not self._in_turn:
			return
		turn_id = params.get("turnId") or (params.get("turn") or {}).get("id")
		if turn_id:
			# A resumed thread can report usage for its last turn before the new id is known.
			if self._turn_id is None and method == "thread/tokenUsage/updated":
				self._early_usage[turn_id] = params
				return
			if self._turn_id is None:
				self._adopt(turn_id)
			if turn_id != self._turn_id:
				return
		if method == "item/agentMessage/delta":
			self._delta(str(params.get("itemId", "")), str(params.get("delta", "")))
		elif method == "item/reasoning/summaryTextDelta":
			item = f"{params.get('itemId', '')}:{params.get('summaryIndex', 0)}"
			self._events.put(Reasoning(item, str(params.get("delta", ""))))
		elif method == "item/completed":
			item = params.get("item") or {}
			if item.get("type") == "mcpToolCall":
				self._events.put(ToolItem(str(item.get("tool", "")), item.get("status") == "completed"))
			elif kind := _FILE_ITEMS.get(item.get("type")):
				self._changes.pop(str(item.get("id")), None)
				# The app already shows its own no. Any other is from Codex's reviewer.
				if item.get("status") != "declined" or str(item.get("id")) not in self._asked:
					self._events.put(FileStep(kind, item.get("status") == "completed", str(item.get("id") or "")))
		elif method == "item/started" and (params.get("item") or {}).get("type") == "fileChange":
			self._changes[str(params["item"].get("id"))] = params["item"]
		elif method == "error":
			if not params.get("willRetry"):
				self._error = params.get("error") if isinstance(params.get("error"), dict) else {}
		elif method == "thread/tokenUsage/updated":
			self._usage(params)
		elif method == "turn/completed":
			self._completed(params.get("turn") or {})

	# Every server request gets an answer; only shell, file and question requests reach the owner.
	async def on_request(self, method: str, params: dict) -> dict:
		if method in _APPROVALS:
			kind, name, keys = _APPROVALS[method]
			if not self._in_turn:
				return {"decision": "decline"}
			# No sandbox is proven for a skill's scripts, so the owner isn't even asked.
			if kind == "codex_command" and get_skills().is_reached_by(str(params.get("command", "")), str(params.get("cwd") or "")):
				return {"decision": "decline"}
			self._asked.add(str(params.get("itemId")))
			if self._files:
				return {"decision": "accept" if await self._allows(kind, params) else "decline"}
			args = {k: params[k] for k in keys if params.get(k) is not None}
			answer = await self._ask(kind, summarize(name, args))
			return {"decision": _DECISIONS[answer.decision]}
		if method == "item/tool/requestUserInput":
			return await self._questions(params)
		if method == "mcpServer/elicitation/request":
			return await self._elicitation(params)
		if method == "item/permissions/requestApproval":
			return {"permissions": {}}  # BT never widens the sandbox
		if method in ("execCommandApproval", "applyPatchApproval"):
			return {"decision": "denied"}
		raise NotHandled(method)

	# In a chat with files the app asks. What can't be shown to the owner isn't allowed.
	async def _allows(self, kind: str, params: dict) -> bool:
		question = codex_ask(params, None if kind == "codex_command" else self._changes.get(str(params.get("itemId")), {}))
		if question is None or self.io.ask is None:
			self._events.put(Declined(kind.removeprefix("codex_")))
			return False
		if kind == "codex_command":
			if codex_allows(params, self._files.folder, self._rules):
				return True
			question = replace(question, rule=codex_rule(params, self._files.folder))
		answer = await self.io.ask(question)
		if answer.allow and answer.always and question.rule:
			self._rules = (*self._rules, question.rule)  # the app sends it with the next turn
		if answer.reason and not answer.allow and self._turn_id:
			self._spawn(self._steer(answer.reason, self._turn_id))
		return answer.allow

	# Codex's answer to a question has no room for words, so they go in beside it.
	async def _steer(self, text: str, turn_id: str) -> None:
		try:
			await self._server.request("turn/steer", {
				"threadId": self._thread, "expectedTurnId": turn_id, "input": [{"type": "text", "text": text, "text_elements": []}],
			}, STEER_SECONDS)
		except (AppServerGone, RpcError, TimeoutError) as exc:
			log.warning("codex steer failed error_type=%s", type(exc).__name__)

	async def _ask(self, kind: str, summary: str) -> Answer:
		if not self._asks:
			self._events.put(Declined(kind.removeprefix("codex_")))
			return Answer("decline", None)
		return await APPROVALS.ask(self._session_id, "codex", kind, summary, remember=False)

	# BT's own tools never ask the owner (phase 3). A ChatGPT app's ask (such as before sending
	# mail) goes to the owner's approval card; a URL to open can't be shown there, so it's refused.
	async def _elicitation(self, params: dict) -> dict:
		server = str(params.get("serverName", ""))
		if server == "bt":
			return {"action": "accept", "content": None}
		if not self._in_turn or params.get("mode") == "url":
			return {"action": "decline", "content": None}
		answer = await self._ask("codex_app", summarize(server, {"message": str(params.get("message", ""))}))
		if answer.decision in ("accept", "accept_for_session"):
			return {"action": "accept", "content": {}}
		return {"action": answer.decision, "content": None}

	async def _questions(self, params: dict) -> dict:
		questions = [q for q in params.get("questions") or [] if isinstance(q, dict) and q.get("id")]
		if not self._in_turn or not questions:
			return {"answers": {}}
		answer = await self._ask("codex_question", summarize("question", {
			"text": " / ".join(str(q.get("question", "")) for q in questions),
		}))
		if answer.decision == "cancel" or not answer.feedback:
			return {"answers": {}}
		return {"answers": {q["id"]: {"answers": [answer.feedback]} for q in questions}}

	def on_exit(self) -> None:
		self.dead = True
		self._closed.set()
		if self._in_turn:
			log.warning("codex app-server exited mid-turn")
			self._end(TurnEnd("failed", Failure("crashed", "AppServerGone", True)), "error")

	# -- internals --

	def _delta(self, item: str, text: str) -> None:
		if item not in self._offsets:
			if self._offsets:
				# Keep text after a tool call apart from the text before it.
				self._events.put(TextDelta(item, 0, "\n\n"))
			elif self._call:
				self._call.output()
				self._call.visible()
			self._offsets[item] = 2 if self._offsets else 0
		self._events.put(TextDelta(item, self._offsets[item], text))
		self._offsets[item] += len(text)

	async def context_used(self) -> ContextUse | None:
		return self._context

	def _usage(self, params: dict) -> None:
		said = params.get("tokenUsage") or {}
		last = said.get("last") or {}
		self._provider.observed.note_window(self._running, said.get("modelContextWindow"))
		# The last request held the whole thread; `total` adds up every request so far.
		used, window = number(last.get("totalTokens")), number(said.get("modelContextWindow"))
		self._context = ContextUse(int(used), int(window)) if used is not None and window else self._context
		if self._call:
			self._call.usage(SimpleNamespace(
				prompt_tokens=last.get("inputTokens"), completion_tokens=last.get("outputTokens"),
			))

	def _completed(self, turn: dict) -> None:
		status = turn.get("status")
		if status == "completed":
			STATUS.clear_limited("codex")
			# A turn from before the rejection could have run on what was left of the old sign-in.
			if self._was_rejected:
				STATUS.clear_rejected("codex")
			self._end(TurnEnd("completed"), "completed")
		elif status == "interrupted":
			self._end(TurnEnd("interrupted"), "cancelled")
		else:
			error = turn.get("error") if isinstance(turn.get("error"), dict) else self._error
			self._in_turn = False  # nothing after this belongs to the turn
			self._spawn(self._fail(error))

	async def _fail(self, error: dict | None) -> None:
		failure = failure_from(error, None)
		if failure.kind == "usage_limit":
			reset_at = await self._provider.reset_at()
			failure = Failure("usage_limit", USAGE_LIMIT, True, reset_at)
			if reset_at is None:
				STATUS.invalidate("codex")
			else:
				STATUS.mark_limited("codex", reset_at)
		elif failure.kind == "auth":
			# A turn from before the latest sign-in says nothing about it.
			if self._sign_in == STATUS.sign_ins:
				STATUS.mark_rejected("codex")
			else:
				STATUS.invalidate("codex")
		log.warning("codex turn failed kind=%s", failure.kind)
		self._end(TurnEnd("failed", failure), "error")

	# Queues the TurnEnd before telemetry, so a failed publish cannot lose it.
	def _end(self, end: TurnEnd, status: str) -> None:
		self._in_turn = False
		self._events.put(end)
		if self._call and self.io.telemetry:
			self._call.finish(status)
			self._spawn(self._publish(self.io.telemetry))

	@staticmethod
	async def _publish(telemetry) -> None:
		try:
			await telemetry.publish()
		except Exception as exc:
			log.warning("codex telemetry publish failed error_type=%s", type(exc).__name__)

	def _spawn(self, coro) -> None:
		task = asyncio.create_task(coro)
		self._tasks.add(task)
		task.add_done_callback(self._tasks.discard)


class CodexProvider:
	key = "codex"

	def __init__(self, app_server: AppServer = APP_SERVER, files_server: AppServer = FILES_SERVER):
		self.server = app_server
		self.files_server = files_server
		self.controls = Controls()  # the app-server doesn't list what it supports
		self.observed = Observed(self._read_limits)
		for server in {app_server, files_server}:  # a job has one for both
			server.on_global("account/rateLimits/updated", self._merge_limits)
		# A sign-in or sign-out changes what the status check would say.
		app_server.on_global("account/updated", self._account_updated)
		app_server.on_global("account/login/completed", self._signed_in)

	@property
	def model(self) -> str:
		return get_config().codex_model or "default"

	def _account_updated(self, params: dict) -> None:
		if "authMode" in params and params["authMode"] is None:
			self.observed.clear()
			self.files_server.retire()
		STATUS.invalidate("codex")

	# The new sign-in may be another account, so the old one's limits no longer apply.
	def _signed_in(self, params: dict) -> None:
		if params.get("success") is True:
			STATUS.sign_ins += 1
			self.observed.clear()
			STATUS.clear_limited("codex")
			STATUS.clear_rejected("codex")
			self.files_server.retire()  # it would keep the old account
		else:
			STATUS.invalidate("codex")

	def _merge_limits(self, params: dict) -> None:
		limits, now, emitted = params.get("rateLimits"), time.time(), number(params.get("emittedAtMs"))
		if isinstance(limits, dict):
			sent_at = now if emitted is None else min(emitted / 1000, now)
			self.observed.record(*usage_readings(limits.get("limitId"), limits, "session", sent_at))

	async def _read_limits(self) -> bool:
		# Dated from the question, so an update sent while it was open still counts as newer.
		asked_at, drops = time.time(), self.observed.drops
		try:
			reply = await self.server.request("account/rateLimits/read", None, timeout=USAGE_READ_SECS)
		except (AppServerGone, RpcError, TimeoutError) as exc:
			log.warning("codex rate limit read failed error_type=%s", type(exc).__name__)
			return False
		if drops != self.observed.drops:
			return False  # the sign-in changed meanwhile
		by_id, one = reply.get("rateLimitsByLimitId"), reply.get("rateLimits")
		if by_id and isinstance(by_id, dict):
			self.observed.record_all([
				r for limit_id, snapshot in by_id.items() if isinstance(snapshot, dict)
				for r in usage_readings(limit_id, snapshot, "account", asked_at)
			], asked_at)
			return True
		# Older versions send one limit, which can't say that the others are gone.
		if isinstance(one, dict):
			self.observed.record(*usage_readings(one.get("limitId"), one, "account", asked_at))
			return True
		return False

	# A window that has already reset says nothing about the current limit. Other limits cover one model each, and
	# Codex doesn't say which one stopped a turn.
	def _spent_reset(self) -> float | None:
		now = time.time()
		return max((
			r.resets_at for r in self.observed.usage
			if r.limit_id == "codex" and (r.used_percent or 0) >= 100 and r.resets_at is not None and r.resets_at > now
		), default=None)

	# When the spent window frees up, from the last snapshot or a fresh read.
	async def reset_at(self) -> float | None:
		found = self._spent_reset()
		if found is not None:
			return found
		await self.observed.refresh(force=True)
		return self._spent_reset()

	async def open_session(self, conv: Conversation, resume_ref: str | None) -> CodexSession:
		server = self.files_server if conv.files else self.server
		await server.ensure()
		cfg = get_config()
		sandbox, policy, reviewer = CODEX_MODES[conv.files.mode if conv.files else "read-only"]
		if conv.instructions and not conv.tools:
			config = thread_config(None)
		else:
			config = thread_config(conv.tool_server if cfg.direct else (cfg.mcp_url, TOKENS.issue(conv.session_id)))
		params: dict[str, Any] = {
			"cwd": conv.files.folder if conv.files else cfg.codex_cwd,
			"sandbox": sandbox,
			"approvalPolicy": policy,
			"approvalsReviewer": reviewer,
			"baseInstructions": conv.instructions or render_system_prompt(surface="text", provider="codex"),
			"config": files_config(config) if conv.files else config,
		}
		if conv.instructions:
			params["ephemeral"] = True
		if model := conv.model or cfg.codex_model:
			params["model"] = model
		if resume_ref is None:
			result = await server.request("thread/start", params)
		else:
			result = await self._resume(server, {**params, "threadId": resume_ref, "excludeTurns": True})
		session = CodexSession(self, result["thread"]["id"], conv, result.get("model"), server)
		server.attach(session.native_ref, session)
		return session

	async def _resume(self, server: AppServer, params: dict) -> dict:
		try:
			return await server.request("thread/resume", params)
		except RpcError as exc:
			if "archived" not in exc.message.lower():
				raise
		await server.request("thread/unarchive", {"threadId": params["threadId"]})
		return await server.request("thread/resume", params)

	async def models(self) -> list[Model]:
		await self.server.ensure()
		listed: list[dict[str, Any]] = []
		params: dict[str, Any] = {}
		while True:
			page = await self.server.request("model/list", params, MODEL_LIST_SECS)
			listed += page["data"]
			if not page.get("nextCursor"):
				break
			params = {"cursor": page["nextCursor"]}
		return [
			Model(
				m["id"], m.get("displayName") or m["id"], m.get("isDefault") is True,
				efforts=None if (efforts := m.get("supportedReasoningEfforts")) is None else tuple(e["reasoningEffort"] for e in efforts),
				default_effort=m.get("defaultReasoningEffort"),
				input_types=None if (inputs := m.get("inputModalities")) is None else tuple(inputs), native=m.get("model"),
			)
			for m in listed if not m.get("hidden")
		]

	async def status(self) -> ProviderStatus:
		return await STATUS.get("codex")
