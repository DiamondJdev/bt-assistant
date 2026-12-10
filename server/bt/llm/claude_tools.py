"""BT's tool registry and the client's tools, served to Claude as one in-process MCP server."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from claude_agent_sdk import McpSdkServerConfig, SdkMcpTool, create_sdk_mcp_server, tool

from bt.llm.provider import TurnIO
from bt.llm.tool_catalog import CatalogTool, catalog
from bt.tools.registry import ToolContext

SERVER = "bt"
PREFIX = f"mcp__{SERVER}__"


def _sdk_tool(entry: CatalogTool) -> SdkMcpTool[Any]:
	async def handler(args: dict[str, Any]) -> dict[str, Any]:
		return {"content": [{"type": "text", "text": await entry.run(args)}]}

	return tool(entry.name, entry.description, entry.input_schema)(handler)


# BT's own chat: no tool asks for approval here.
def bt_mcp_server(
	ctx: ToolContext | None, client_tools: Sequence[dict[str, Any]], io: Callable[[], TurnIO]
) -> tuple[McpSdkServerConfig, list[str]]:
	tools = [_sdk_tool(t) for t in catalog(ctx, client_tools, io, conversation_tool=True)]
	return create_sdk_mcp_server(SERVER, tools=tools), [PREFIX + t.name for t in tools]
