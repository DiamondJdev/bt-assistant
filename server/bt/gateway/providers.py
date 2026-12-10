"""Provider sign-in routes. OriginMiddleware guards them like every other route."""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException

from bt.llm import codex_login, codex_rpc

log = logging.getLogger("bt.gateway.providers")
router = APIRouter()

NO_LOGIN = "No Codex sign-in has been started."
START_FAILED = "Could not start the Codex sign-in."


@router.post("/providers/codex/login")
async def start_codex_login() -> dict:
	try:
		state = await codex_login.CODEX_LOGIN.start()
	except (codex_rpc.AppServerGone, codex_rpc.RpcError, KeyError, TypeError) as exc:
		log.warning("codex sign-in start failed error_type=%s", type(exc).__name__)
		raise HTTPException(503, START_FAILED) from None
	return state.wire()


@router.get("/providers/codex/login")
def get_codex_login() -> dict:
	state = codex_login.CODEX_LOGIN.current()
	if state is None:
		raise HTTPException(404, NO_LOGIN)
	return state.wire()


@router.delete("/providers/codex/login")
async def cancel_codex_login() -> dict:
	state = await codex_login.CODEX_LOGIN.cancel()
	if state is None:
		raise HTTPException(404, NO_LOGIN)
	return state.wire()
