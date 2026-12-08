"""BT's tool registry and the client's tools, served to Claude as one in-process MCP server."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import Any
from uuid import uuid4

from claude_agent_sdk import McpSdkServerConfig, SdkMcpTool, create_sdk_mcp_server, tool

from bt.llm.provider import TurnIO
from bt.tools.registry import ToolContext, ToolSpec, load_builtins, run_tool, specs

SERVER = "bt"
PREFIX = f"mcp__{SERVER}__"


def _text(text: str) -> dict[str, Any]:
	return {"content": [{"type": "text", "text": text}]}


def _registry_tool(spec: ToolSpec, ctx: ToolContext) -> SdkMcpTool[Any]:
	schema = {"type": "object", "properties": spec.properties, "required": list(spec.required)}

	async def handler(args: dict[str, Any]) -> dict[str, Any]:
		return _text(await run_tool(spec, ctx, args))

	return tool(spec.name, spec.description, schema)(handler)


def _client_tool(declared: dict[str, Any], ctx: ToolContext, io: Callable[[], TurnIO]) -> SdkMcpTool[Any]:
	fn = declared["function"]
	name = fn["name"]
	schema = fn.get("parameters") or {"type": "object", "properties": {}}

	async def handler(args: dict[str, Any]) -> dict[str, Any]:
		call_client = io().call_client
		if call_client is None:
			return _text(f"{name} is not available right now.")
		content = await call_client(str(uuid4()), name, json.dumps(args))
		ctx.used.append(name)
		return _text(content)

	return tool(name, fn.get("description", ""), schema)(handler)


def bt_mcp_server(
	ctx: ToolContext | None, client_tools: Sequence[dict[str, Any]], io: Callable[[], TurnIO]
) -> tuple[McpSdkServerConfig, list[str]]:
	tools: list[SdkMcpTool[Any]] = []
	if ctx is not None:
		load_builtins()
		tools = [_registry_tool(spec, ctx) for spec in specs()]
		tools += [_client_tool(t, ctx, io) for t in client_tools]
	return create_sdk_mcp_server(SERVER, tools=tools), [PREFIX + t.name for t in tools]
