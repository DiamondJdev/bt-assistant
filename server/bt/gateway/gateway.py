"""HTTP and voice access to the private assistant."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.routing import Route
from pydantic import BaseModel, Field

from bt.approvals import APPROVALS, Decision
from bt.config import CONFIG, PROVIDERS
from bt.gateway.attachments import router as attachments_router
from bt.gateway.chat_ws import ANSWERED, STOPPED, ChatText, ProviderKey, failure_reply, fallback_wire
from bt.gateway.chat_ws import router as chat_ws_router
from bt.gateway.direct import router as direct_router
from bt.gateway.library import router as library_router
from bt.gateway.mcp import MCP
from bt.gateway.origin import OriginMiddleware
from bt.gateway.providers import router as providers_router
from bt.job_runner import JOBS
from bt.library import get_memory
from bt.llm import capabilities
from bt.llm import sessions as llm_sessions
from bt.llm import turns
from bt.llm.provider import Conversation, TurnIO
from bt.llm.status import STATUS, ollama_status
from bt.scheduler import SCHEDULER
from bt.titler import TITLER
from bt.tools.registry import default_context
from bt.llm import codex_rpc
from bt.transcript import attachments, memory_edits
from bt.transcript.store import ShownTurn, get_store

log = logging.getLogger("bt.gateway")
store = get_store()
SWEEP_SECS = 6 * 3600
Limit = Annotated[int, Query(ge=1, le=1_000_000)]
STATIC = Path(__file__).parents[1] / "client"


async def _sweep_attachments() -> None:
	while True:
		try:
			await asyncio.to_thread(attachments.sweep, store)
		except (OSError, sqlite3.Error) as exc:
			log.warning("attachment sweep failed error_type=%s", type(exc).__name__)
		await asyncio.sleep(SWEEP_SECS)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
	CONFIG.validate_access()
	CONFIG.validate_llm()
	app.state.voice_busy = False
	app.state.voice_services = None
	if CONFIG.voice_enabled:
		from bt.voice.routes import load_speech_services

		app.state.voice_services = load_speech_services()
		await app.state.voice_services  # fail startup if voice cannot load
	sweeping = asyncio.create_task(_sweep_attachments())
	try:
		memory_edits.recover(store)  # before anything reads or writes memories
		APPROVALS.start()
		# A mounted app's own lifespan never runs, so BT runs the MCP session manager.
		async with MCP.running():
			JOBS.start()
			SCHEDULER.start()
			TITLER.start()
			try:
				yield
			finally:
				await TITLER.stop()
				await SCHEDULER.stop()
				await JOBS.stop()  # before the actions it waits for, and while its provider can still reach /mcp
	finally:
		sweeping.cancel()
		await asyncio.gather(sweeping, return_exceptions=True)
		app.state.voice_services = None
		# Last in, first out, and one that fails doesn't leave the rest open.
		async with AsyncExitStack() as closing:
			closing.callback(store.close)
			# Started on first use, never at boot; stopped with the server.
			closing.push_async_callback(codex_rpc.APP_SERVER.close)
			closing.push_async_callback(llm_sessions.SESSIONS.close_all)
			closing.push_async_callback(APPROVALS.stop)


app = FastAPI(lifespan=lifespan)
app.add_middleware(OriginMiddleware)
app.include_router(chat_ws_router)
app.include_router(direct_router)
app.include_router(attachments_router)
app.include_router(providers_router)
app.include_router(library_router)
# A Route, not a Mount: a mount redirects /mcp to /mcp/, which MCP clients do not follow.
app.router.routes.append(Route("/mcp", endpoint=MCP))
if STATIC.exists():
	app.mount("/static", StaticFiles(directory=STATIC), name="client")

if CONFIG.voice_enabled:
	from bt.voice.routes import router as voice_router

	app.include_router(voice_router)

if CONFIG.dev_ui_enabled:
	from bt.devui.routes import router as devui_router

	app.include_router(devui_router)


class ChatRequest(BaseModel):
	text: ChatText
	session_id: str | None = Field(default=None, max_length=128)
	provider: ProviderKey | None = None


class ChatResponse(BaseModel):
	session_id: str
	text: str
	compute: str
	tools_used: list[str] = []
	provider: str = ""
	fallback_from: str | None = None
	fallback: dict[str, Any] | None = None


@app.get("/")
def client() -> FileResponse:
	return FileResponse(STATIC / "index.html")


@app.get("/health")
def health() -> dict[str, str]:
	return {"status": "ok"}


@app.get("/ready", response_model=None)
async def ready() -> dict | JSONResponse:
	try:
		await asyncio.to_thread(store.check)
		key = CONFIG.active_provider
		# Ollama is checked live, as before; Claude's check spawns a CLI, so it is cached.
		current = await (ollama_status() if key == "ollama" else STATUS.get(key))
		if not current.installed:
			return _unavailable(current.message or "Provider is not available")
		return {"status": "ready", "voice_enabled": CONFIG.voice_enabled, "providers": [current.wire()]}
	except (ValueError, KeyError, TypeError, OSError, RuntimeError, sqlite3.Error):
		log.exception("readiness check failed")
		return _unavailable("Server check failed")


@app.get("/providers")
async def providers(refresh: bool = False) -> list[dict]:
	if refresh:  # the owner asked, as in the Mac runtime's status()
		for key in PROVIDERS:
			STATUS.clear_rejected(key)
	return [status.wire() for status in await STATUS.all()]


# This host's own subscriptions, for choosing where a job can run. The Mac's are never in here.
@app.get("/providers/capabilities")
async def provider_capabilities() -> list[dict[str, Any]]:
	return [await capabilities.answer(llm_sessions.SESSIONS.provider(key)) for key in PROVIDERS]


def _unavailable(reason: str) -> JSONResponse:
	return JSONResponse({"status": "unavailable", "reason": reason}, status_code=503)


@app.get("/config")
def config() -> dict[str, bool | str]:
	return {"voice_enabled": CONFIG.voice_enabled, "provider": CONFIG.active_provider, "model": CONFIG.active_model}


@app.get("/sessions")
async def sessions(q: Annotated[str, Query(max_length=200)] = "", limit: Limit = 50) -> list[dict]:
	return await asyncio.to_thread(store.list_sessions, q.strip(), limit)


@app.get("/memories")
async def memories() -> list[dict[str, str]]:
	try:
		index = await asyncio.to_thread(get_memory().index)
	except OSError as exc:
		raise HTTPException(503, "BT can't read its memory folder.") from exc
	return [{"name": m.name, "description": m.description, "type": m.type, "updated": m.updated} for m in index]


@app.post("/sessions")
async def new_session() -> dict[str, str]:
	return {"session_id": await asyncio.to_thread(store.new_session)}


@app.get("/history")
async def get_history(session_id: str, branch_id: str | None = None, limit: Limit = 200) -> list[ShownTurn]:
	try:
		return await asyncio.to_thread(store.shown_history, session_id, branch_id, limit)
	except KeyError:
		raise HTTPException(404, "Conversation not found") from None


class RequestDecision(BaseModel):
	decision: Decision
	feedback: str | None = Field(default=None, max_length=2000)


# The browser client chats over POST /chat with no socket, so it polls for requests here.
@app.get("/requests")
async def list_requests() -> list[dict]:
	return [row.wire() for row in await asyncio.to_thread(APPROVALS.pending)]


# async: answering resolves a Future and schedules sends on the event loop.
@app.post("/requests/{request_id}", status_code=204)
async def answer_request(request_id: str, body: RequestDecision) -> Response:
	if not APPROVALS.answer(request_id, body.decision, body.feedback):
		raise HTTPException(409, ANSWERED)
	return Response(status_code=204)


@app.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest) -> ChatResponse:
	session_id = req.session_id or await asyncio.to_thread(store.new_session)
	try:
		with store.conversation(session_id):
			try:
				ctx = default_context(session_id, "text") if CONFIG.tools_enabled else None
				conv = Conversation(session_id, ctx)
				result = await turns.answer_turn(
					session_id, req.text, None, conv, TurnIO(), None, store=store, provider=req.provider
				)
				return ChatResponse(
					session_id=session_id,
					text=result.text,
					compute=result.compute,
					tools_used=list(result.tools_used),
					provider=result.provider,
					fallback_from=result.fallback_from,
					fallback=fallback_wire(result.fell_back) if result.fell_back else None,
				)
			except asyncio.CancelledError:
				raise HTTPException(409, STOPPED) from None  # the conversation was deleted
			except Exception as exc:
				log.exception("chat request failed for %s", session_id)
				text, extra = failure_reply(exc)
				raise HTTPException(502, {"message": text, **extra, "session_id": session_id}) from None
	except KeyError:
		raise HTTPException(404, "Conversation not found") from None
	except RuntimeError:
		raise HTTPException(409, "Conversation is busy. Disconnect voice or wait for the current reply.") from None
