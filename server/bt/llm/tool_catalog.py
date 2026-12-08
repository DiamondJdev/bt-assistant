"""One conversation's tools (BT's registry plus the client's), for every MCP server BT runs."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from bt.approvals import APPROVALS
from bt.llm.provider import TurnIO
from bt.tools.registry import ToolContext, ToolSpec, load_builtins, run_tool, specs

SUMMARY_CHARS = 500
VALUE_CHARS = 80


@dataclass(frozen=True)
class CatalogTool:
	name: str
	description: str
	input_schema: dict[str, Any]
	needs_approval: bool
	run: Callable[[dict[str, Any]], Awaitable[str]]
	required: tuple[str, ...] = ()


def _registry_tool(spec: ToolSpec, ctx: ToolContext) -> CatalogTool:
	async def run(args: dict[str, Any]) -> str:
		return await run_tool(spec, ctx, args)

	schema = {"type": "object", "properties": spec.properties, "required": list(spec.required)}
	return CatalogTool(spec.name, spec.description, schema, spec.needs_approval, run, spec.required)


def _client_tool(declared: dict[str, Any], io: Callable[[], TurnIO]) -> CatalogTool:
	fn = declared["function"]
	name = fn["name"]

	async def run(args: dict[str, Any]) -> str:
		call_client = io().call_client
		if call_client is None:
			return f"{name} is not available right now."
		return await call_client(str(uuid4()), name, json.dumps(args))

	schema = fn.get("parameters") or {"type": "object", "properties": {}}
	return CatalogTool(name, fn.get("description", ""), schema, False, run)


def catalog(ctx: ToolContext | None, client_tools: Sequence[dict[str, Any]], io: Callable[[], TurnIO]) -> list[CatalogTool]:
	if ctx is None:
		return []
	load_builtins()
	return [_registry_tool(s, ctx) for s in specs()] + [_client_tool(t, io) for t in client_tools]


def _short(value: Any) -> str:
	text = value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=str)
	return text if len(text) <= VALUE_CHARS else text[:VALUE_CHARS] + "…"


# What an approval card shows. Required fields (a memory's name) come first, and each value
# is cut on its own, so a long body cannot push them out of view.
def summarize(name: str, args: dict[str, Any], first: tuple[str, ...] = ()) -> str:
	keys = [k for k in first if k in args] + sorted(k for k in args if k not in first)
	return (f"{name} " + ", ".join(f"{k}={_short(args[k])}" for k in keys))[:SUMMARY_CHARS]


# An outside agent's call: tools that need approval are saved for the owner and run on accept.
# The request id stays out of the reply, so the agent cannot answer its own request.
async def run_for_agent(tool: CatalogTool, args: dict[str, Any]) -> str:
	if not tool.needs_approval:
		return await tool.run(args)
	await APPROVALS.queue("mcp", tool.name, summarize(tool.name, args, tool.required), args)
	return f"Queued for the owner's approval. BT runs {tool.name} if the owner accepts."
