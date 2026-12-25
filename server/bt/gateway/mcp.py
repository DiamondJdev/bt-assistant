"""BT's tools over streamable-HTTP MCP at /mcp, for Codex conversations and outside agents."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPASGIApp, StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from bt.approvals import AGENT_SESSION
from bt.config import get_config
from bt.llm.provider import TurnIO
from bt.llm.tokens import TOKENS, Caller
from bt.llm.tool_catalog import CatalogTool, catalog, run_for_agent
from bt.tools.registry import ToolFailure, default_context

log = logging.getLogger("bt.mcp")

BEARER = "bearer "
Resolve = Callable[[str], Caller | None]


def _caller(headers: Any, resolve: Resolve) -> Caller | None:
	value = headers.get("authorization") or ""
	if not value.lower().startswith(BEARER):
		return None
	return resolve(value[len(BEARER):].strip())


def _tools(caller: Caller) -> list[CatalogTool]:
	from bt.llm import turns  # imported late: the Mac's runtime lacks packages that turns needs

	if not get_config().tools_enabled:
		return []
	if caller.kind == "agent":
		return catalog(default_context(AGENT_SESSION, "text"), (), TurnIO)
	sid = caller.session_id or ""
	live = turns.LIVE.get(sid)
	if live is None:
		return catalog(default_context(sid, "text"), (), TurnIO, conversation_tool=True)
	conv, io = live
	if conv.tools is not None:
		return list(conv.tools)
	return catalog(conv.ctx, conv.client_tools, lambda: io, conversation_tool=True)


def _result(text: str, error: bool = False) -> types.CallToolResult:
	return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=error)


# Checks the bearer token before MCP sees the request. A session manager runs once,
# so each app lifespan starts a new one through running().
class McpEndpoint:
	def __init__(
		self,
		resolve: Resolve = TOKENS.resolve,
		tools: Callable[[Caller], list[CatalogTool]] = _tools,
		# The bearer check in __call__ guards /mcp, and the tailnet host name is not loopback.
		security: TransportSecuritySettings = TransportSecuritySettings(enable_dns_rebinding_protection=False),
	) -> None:
		self._resolve = resolve
		self._tools = tools
		self._security = security
		self._server = Server("bt", on_list_tools=self._list_tools, on_call_tool=self._call_tool)
		self._app: StreamableHTTPASGIApp | None = None

	def _request_caller(self, ctx: Any) -> Caller:
		caller = _caller(ctx.request.headers, self._resolve) if ctx.request is not None else None
		if caller is None:
			# The ASGI guard already refused this; a revoke can land between the two checks.
			raise PermissionError("Unauthorized")
		return caller

	async def _list_tools(self, ctx: Any, params: Any) -> types.ListToolsResult:
		tools = self._tools(self._request_caller(ctx))
		return types.ListToolsResult(
			tools=[types.Tool(name=t.name, description=t.description, input_schema=t.input_schema) for t in tools]
		)

	async def _call_tool(self, ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
		caller = self._request_caller(ctx)
		tool = next((t for t in self._tools(caller) if t.name == params.name), None)
		if tool is None:
			return _result(f"No tool named {params.name} is available.", error=True)
		args = dict(params.arguments or {})
		text = await (run_for_agent(tool, args) if caller.kind == "agent" else tool.run(args))
		return _result(text, error=isinstance(text, ToolFailure))

	@asynccontextmanager
	async def running(self) -> AsyncIterator[None]:
		manager = StreamableHTTPSessionManager(
			app=self._server,
			json_response=True,
			stateless=True,
			security_settings=self._security,
		)
		async with manager.run():
			self._app = StreamableHTTPASGIApp(manager)
			try:
				yield
			finally:
				self._app = None

	async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
		if _caller(HTTPConnection(scope).headers, self._resolve) is None:
			log.warning("mcp request refused reason=unauthorized")
			await JSONResponse({"detail": "Unauthorized"}, status_code=401)(scope, receive, send)
			return
		if self._app is None:
			await JSONResponse({"detail": "MCP is not running"}, status_code=503)(scope, receive, send)
			return
		await self._app(scope, receive, send)


MCP = McpEndpoint()
