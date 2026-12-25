"""BT's tool registry and the client's tools, served to Claude as one in-process MCP server."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from claude_agent_sdk import McpSdkServerConfig, SdkMcpTool, create_sdk_mcp_server, tool

from bt.config import get_config
from bt.llm.provider import Conversation, TurnIO
from bt.llm.tool_catalog import CatalogTool, catalog, client_catalog
from bt.tools.registry import ToolFailure

SERVER = "bt"
PREFIX = f"mcp__{SERVER}__"


def _sdk_tool(entry: CatalogTool) -> SdkMcpTool[Any]:
	async def handler(args: dict[str, Any]) -> dict[str, Any]:
		text = await entry.run(args)
		return {"content": [{"type": "text", "text": text}], "is_error": isinstance(text, ToolFailure)}

	return tool(entry.name, entry.description, entry.input_schema)(handler)


# BT's own chat: no tool asks for approval here.
def bt_mcp_server(conv: Conversation, io: Callable[[], TurnIO]) -> tuple[McpSdkServerConfig, list[str]]:
	if conv.tools is not None:
		entries = list(conv.tools)
	elif get_config().direct:
		entries = client_catalog(conv, io)
	else:
		entries = catalog(conv.ctx, conv.client_tools, io, conversation_tool=True)
	tools = [_sdk_tool(t) for t in entries]
	return create_sdk_mcp_server(SERVER, tools=tools), [PREFIX + t.name for t in tools]
