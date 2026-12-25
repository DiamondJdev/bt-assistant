"""Streaming text chat over a WebSocket, with tools the client offers."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from contextlib import ExitStack, suppress
from dataclasses import dataclass
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Query, WebSocket
from pydantic import AfterValidator, BaseModel, Field, TypeAdapter, ValidationError

from bt.approvals import APPROVALS, Decision, RequestRow
from bt.config import CONFIG
from bt.llm import turns
from bt.llm.handoff import READ_TOOL
from bt.llm.provider import BothUnavailable, Conversation, Failure, Fallback, TurnFailed, TurnIO
from bt.llm.status import STATUS, ProviderStatus
from bt.llm.telemetry import TurnMetrics
from bt.tools.registry import ToolFailure, default_context, openai_tools
from bt.transcript.store import get_store

log = logging.getLogger("bt.gateway")
router = APIRouter()
store = get_store()

CLIENT_TOOL_TIMEOUT_SECS = 120.0
CLIENT_TOOL_EXECUTION_TIMEOUT_SECS = 120.0
MAX_CONTEXT_CHARS = 4000
MAX_FRAME_BYTES = 64_000  # the server allows more, for the Mac app's replies on /runtime/v1/ws
TOOL_NAME = re.compile(r"^[a-zA-Z0-9_-]+$")

BUSY = "Conversation is busy. Disconnect voice or wait for the current reply."
FAILED = "Response failed. Try again."
STOPPED = "The reply was stopped."
UNRECOGNIZED = "Unrecognized message."
ANSWERED = "That request was already answered."
BOTH_UNAVAILABLE = "Claude and Codex are both unavailable."
PROVIDER_NAMES = {"claude": "Claude", "codex": "Codex", "ollama": "The local model"}
SIGN_IN = {
	"claude": "Run claude auth login on the server.",
	"codex": "Sign in from BT's settings in the Mac app.",
}
ProviderKey = Literal["claude", "codex"]


# The message for one provider's failure, and reset_at when known (clients format it locally).
def _provider_failure(provider: str | None, failure: Failure) -> tuple[str, dict[str, Any]]:
	key = provider or "claude"
	name = PROVIDER_NAMES.get(key, key)
	if failure.kind in ("crashed", "other"):
		return FAILED, {}
	if failure.kind == "too_large":
		return failure.message, {}
	if failure.kind == "auth":
		return " ".join(filter(None, (f"{name} is signed out.", SIGN_IN.get(key)))), {}
	return f"{name}'s usage limit was reached.", ({} if failure.reset_at is None else {"reset_at": failure.reset_at})


# The error message and any extra frame fields for a failed turn.
def failure_reply(exc: BaseException) -> tuple[str, dict[str, Any]]:
	if isinstance(exc, BothUnavailable):
		failures = []
		for provider, failure in exc.failures.items():
			text, extra = _provider_failure(provider, failure)
			if text == FAILED:
				text = f"{PROVIDER_NAMES.get(provider, provider)} failed."
			failures.append({"provider": provider, "kind": failure.kind, "message": text, **extra})
		return BOTH_UNAVAILABLE, {"failures": failures}
	if not isinstance(exc, TurnFailed):
		return FAILED, {}
	return _provider_failure(exc.provider, exc.failure)


def fallback_wire(fell: Fallback) -> dict[str, Any]:
	reset = {} if fell.failure.reset_at is None else {"reset_at": fell.failure.reset_at}
	return {"from": fell.from_provider, "to": fell.to_provider, "kind": fell.failure.kind, **reset}


def _not_blank(value: str) -> str:
	if not value.strip():
		raise ValueError("Enter a message")
	return value


def _uuid(value: str) -> str:
	return str(UUID(value))


# Shared with POST /chat so both paths accept the same text.
ChatText = Annotated[str, Field(min_length=1, max_length=16000), AfterValidator(_not_blank)]


class ClientTool(BaseModel):
	name: str = Field(max_length=64)
	description: str = Field(default="", max_length=2000)
	parameters: dict[str, Any] = Field(default_factory=lambda: {"type": "object", "properties": {}})


class Hello(BaseModel):
	type: Literal["hello"]
	tools: list[ClientTool] = Field(default_factory=list, max_length=64)


class Message(BaseModel):
	type: Literal["message"]
	text: ChatText
	context: str | None = Field(default=None, max_length=MAX_CONTEXT_CHARS)
	# Opt-in timing and token counts for developer builds; never carries message text.
	diagnostics: bool = False
	turn_id: Annotated[str, Field(max_length=36), AfterValidator(_uuid)] | None = None
	# Switches the conversation's provider; ignored while a reply or approval is in progress.
	provider: ProviderKey | None = None


class ToolResult(BaseModel):
	type: Literal["tool_result"]
	id: str
	ok: bool
	content: str = ""


class ToolApproval(BaseModel):
	type: Literal["tool_approval"]
	id: str


# The owner's answer to a saved approval request, from any connected client.
class DecisionFrame(BaseModel):
	type: Literal["decision"]
	request_id: str = Field(max_length=36)
	decision: Decision
	feedback: str | None = Field(default=None, max_length=2000)


Frame = TypeAdapter(
	Annotated[Hello | Message | ToolResult | ToolApproval | DecisionFrame, Field(discriminator="type")]
)


def request_frame(event: str, row: RequestRow) -> dict[str, Any]:
	if event == "request":
		return {"type": "request", "request": row.wire()}
	return {"type": "request_resolved", "id": row.id, "status": row.status, "decision": row.decision}


def _frame_error(exc: ValidationError) -> str:
	err = exc.errors()[0]
	where = err["loc"][:2]
	too_long = err["type"] == "string_too_long"
	if where == ("message", "text"):
		return "Message is too long." if too_long else "Enter a message"
	if where == ("message", "context") and too_long:
		return "Context is too long."
	if where == ("message", "turn_id"):
		return "Turn id must be a UUID."
	if where[:1] == ("hello",):
		return "Tools were rejected: the tool list is malformed."
	return UNRECOGNIZED


# Returns the reason the list is unusable, or None.
def _tools_problem(tools: list[ClientTool]) -> str | None:
	server = {t["function"]["name"] for t in openai_tools()} | {READ_TOOL}
	seen: set[str] = set()
	for t in tools:
		if not TOOL_NAME.match(t.name):
			return f"{t.name!r} is not a valid tool name."
		if t.name in server:
			return f"{t.name} is already a server tool."
		if t.name in seen:
			return f"{t.name} is listed twice."
		seen.add(t.name)
	return None


@dataclass
class _PendingTool:
	waiter: asyncio.Future[ToolResult]
	deadline: asyncio.Timeout
	approved: bool = False


class _Connection:
	def __init__(self, ws: WebSocket, session_id: str):
		self.ws = ws
		self.session_id = session_id
		self.client_tools: list[dict[str, Any]] | None = None
		self.turn: asyncio.Task | None = None
		self.pending: dict[str, _PendingTool] = {}
		self.sending: set[asyncio.Task] = set()

	async def error(self, message: str) -> None:
		await self.ws.send_json({"type": "error", "message": message})

	async def on_frame(self, raw: str | None) -> None:
		try:
			if raw is None:
				raise ValueError("binary frame")
			frame = Frame.validate_json(raw)
		except ValidationError as exc:
			await self.error(_frame_error(exc))
			return
		except ValueError:
			await self.error(UNRECOGNIZED)
			return

		if isinstance(frame, Hello):
			await self.on_hello(frame)
		elif isinstance(frame, Message):
			if self.turn and not self.turn.done():
				# Typing while an approval waits declines it, with the text as feedback.
				if not APPROVALS.decline_for(self.session_id, frame.text):
					await self.error("Wait for the current reply.")
				return
			self.turn = asyncio.create_task(self.run_turn(frame))
		elif isinstance(frame, DecisionFrame):
			if not APPROVALS.answer(frame.request_id, frame.decision, frame.feedback):
				await self.error(ANSWERED)
		elif isinstance(frame, ToolApproval):
			pending = self.pending.get(frame.id)
			now = asyncio.get_running_loop().time()
			live = (pending is not None and not pending.waiter.done()
				and not pending.deadline.expired() and now < pending.deadline.when())
			if live and not pending.approved:
				pending.deadline.reschedule(now + CLIENT_TOOL_EXECUTION_TIMEOUT_SECS)
				pending.approved = True
			await self.ws.send_json({
				"type": "tool_approved" if live else "tool_cancelled",
				"id": frame.id,
			})
		else:
			# Results for unknown or expired calls are dropped.
			pending = self.pending.get(frame.id)
			if pending and not pending.waiter.done():
				pending.waiter.set_result(frame)

	# Approval listeners are sync; the send runs as its own task.
	def on_request_event(self, event: str, row: RequestRow) -> None:
		task = asyncio.get_running_loop().create_task(self._send_quietly(request_frame(event, row)))
		self.sending.add(task)
		task.add_done_callback(self.sending.discard)

	def on_status(self, statuses: list[ProviderStatus]) -> None:
		frame = {"type": "providers", "providers": [s.wire() for s in statuses]}
		task = asyncio.get_running_loop().create_task(self._send_quietly(frame))
		self.sending.add(task)
		task.add_done_callback(self.sending.discard)

	async def _send_quietly(self, frame: dict[str, Any]) -> None:
		with suppress(Exception):
			await self.ws.send_json(frame)

	async def on_hello(self, hello: Hello) -> None:
		if not CONFIG.tools_enabled:
			return
		problem = "send hello before the first message." if self.turn else _tools_problem(hello.tools)
		if problem:
			await self.error(f"Tools were rejected: {problem}")
			if not self.turn:
				self.client_tools = None
			return
		self.client_tools = [{"type": "function", "function": t.model_dump()} for t in hello.tools] or None

	async def run_turn(self, message: Message) -> None:
		with ExitStack() as lease:
			try:
				lease.enter_context(store.conversation(self.session_id))
			except (KeyError, RuntimeError) as exc:
				# The client may already be gone; nothing else to clean up.
				with suppress(Exception):
					await self.error("Conversation not found" if isinstance(exc, KeyError) else BUSY)
				return
			telemetry = self.telemetry(message)
			try:
				await self.answer(message, telemetry)
			except Exception as exc:
				text, extra = failure_reply(exc)
				if telemetry is None:
					log.exception("chat socket turn failed for %s", self.session_id)
					with suppress(Exception):
						await self.ws.send_json({"type": "error", "message": text, **extra})
					return
				# Diagnostics logs stay content-free: error type only.
				telemetry.finish("error")
				reason = f"{exc.failure.kind}/{exc.failure.message}" if isinstance(exc, TurnFailed) else type(exc).__name__
				log.error("chat socket turn failed turn_id=%s error_type=%s", telemetry.turn_id, reason)
				with suppress(Exception):
					await self.ws.send_json({
						"type": "error", "message": text, **extra,
						"turn_id": telemetry.turn_id, "metrics": telemetry.snapshot(),
					})
			except asyncio.CancelledError:
				if telemetry:
					telemetry.finish("cancelled")
				# Usually the client is gone, but deleting the conversation elsewhere ends its reply too.
				with suppress(Exception):
					await self.error(STOPPED)
				raise

	def telemetry(self, message: Message) -> TurnMetrics | None:
		if not message.diagnostics:
			return None
		turn_id = message.turn_id or str(uuid4())

		async def publish(metrics: dict[str, Any]) -> None:
			await self.ws.send_json({"type": "metrics", "turn_id": turn_id, "metrics": metrics})

		return TurnMetrics(turn_id, on_update=publish)

	async def answer(self, message: Message, telemetry: TurnMetrics | None = None) -> None:
		sid = self.session_id
		if telemetry:
			telemetry.context_chars = len(message.context or "")
		ctx = default_context(sid, "text") if CONFIG.tools_enabled else None

		async def delta(text: str) -> None:
			await self.ws.send_json({"type": "delta", "text": text})

		async def fell_back(fell: Fallback) -> None:
			await self.ws.send_json({"type": "fallback", **fallback_wire(fell)})

		conv = Conversation(sid, ctx, tuple(self.client_tools or ()))
		io = TurnIO(self.call_client, telemetry, fell_back)
		result = await turns.answer_turn(
			sid, message.text, message.context, conv, io, delta, store=store, provider=message.provider
		)
		done = {
			"type": "done",
			"text": result.text,
			"compute": result.compute,
			"provider": result.provider,
			"fallback_from": result.fallback_from,
			"tools_used": list(result.tools_used),
		}
		if telemetry:
			telemetry.finish("completed")
			done |= {"turn_id": telemetry.turn_id, "metrics": telemetry.snapshot()}
		await self.ws.send_json(done)

	# Asks the app to run one of its tools and returns prose for the model.
	async def call_client(self, call_id: str, name: str, raw_arguments: str | None) -> str:
		try:
			args = json.loads(raw_arguments or "{}")
		except json.JSONDecodeError:
			args = {}
		waiter: asyncio.Future[ToolResult] = asyncio.get_running_loop().create_future()
		try:
			async with asyncio.timeout(CLIENT_TOOL_TIMEOUT_SECS) as deadline:
				self.pending[call_id] = _PendingTool(waiter, deadline)
				await self.ws.send_json({
					"type": "tool_call",
					"id": call_id,
					"name": name,
					"args": args if isinstance(args, dict) else {},
				})
				result = await waiter
		except TimeoutError:
			log.warning("client tool %s timed out", name)
			await self.ws.send_json({"type": "tool_cancelled", "id": call_id})
			return ToolFailure(f"The app did not answer {name} in time.")
		finally:
			self.pending.pop(call_id, None)
			if not waiter.done():
				waiter.cancel()
		return result.content if result.ok else ToolFailure(f"{name} failed: {result.content}")


@router.websocket("/chat/ws")
async def chat_socket(websocket: WebSocket, session_id: str | None = Query(default=None, max_length=128)) -> None:
	# OriginMiddleware has already rejected cross-site connections.
	await websocket.accept()
	try:
		if session_id:
			await asyncio.to_thread(store.history, session_id, 1)
		else:
			session_id = await asyncio.to_thread(store.new_session)
	except KeyError:
		await websocket.send_json({"type": "error", "message": "Conversation not found"})
		await websocket.close(code=1008, reason="Conversation not found")
		return

	conn = _Connection(websocket, session_id)
	await STATUS.shown()  # may run the CLIs; the read below then comes from the cache
	provider, fallback_from = await asyncio.to_thread(store.conversation_provider, session_id)
	provider = "ollama" if CONFIG.local else (provider or CONFIG.provider)
	# Every client sees every pending request, whichever conversation it has open.
	# Listen before reading, so a request made in between still reaches this client.
	stop_listening = APPROVALS.listen(conn.on_request_event)
	stop_status = None
	try:
		requests = [r.wire() for r in await asyncio.to_thread(APPROVALS.pending)]
		# Clients replace their list with this one, so read it last: a push must never arrive
		# before an older session frame.
		providers = [s.wire() for s in await STATUS.shown()]
		stop_status = STATUS.listen(conn.on_status)
		await conn.ws.send_json({
			"type": "session", "session_id": session_id, "provider": provider,
			"fallback_from": fallback_from if provider != "ollama" else None,
			"providers": providers, "requests": requests,
		})
		while True:
			event = await websocket.receive()
			if event["type"] == "websocket.disconnect":
				break
			raw = event.get("text")
			if raw is not None and len(raw.encode()) > MAX_FRAME_BYTES:
				await websocket.close(code=1009, reason="Message is too big.")
				break
			await conn.on_frame(raw)
	finally:
		stop_listening()
		if stop_status:
			stop_status()
		# A dropped client cancels its turn; no reply is stored.
		if conn.turn and not conn.turn.done():
			conn.turn.cancel()
			with suppress(asyncio.CancelledError):
				await conn.turn
