"""One conversation's tools (BT's registry plus the client's), for every MCP server BT runs."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from bt.approvals import APPROVALS
from bt.llm.handoff import READ_MAX_COUNT, READ_TOOL, read_conversation
from bt.llm.provider import Conversation, TurnIO
from bt.tools.registry import MissingArguments, ToolContext, ToolFailure, ToolSpec, check_required, load_builtins, run_tool, specs
from bt.transcript.store import TranscriptStore, get_store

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


def registry_tool(spec: ToolSpec, ctx: ToolContext) -> CatalogTool:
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
			return ToolFailure(f"{name} is not available right now.")
		return await call_client(str(uuid4()), name, json.dumps(args))

	schema = fn.get("parameters") or {"type": "object", "properties": {}}
	return CatalogTool(name, fn.get("description", ""), schema, False, run)


READ_SCHEMA = {
	"type": "object",
	"properties": {
		"at": {"type": "integer", "minimum": 1, "description": "Position of the newest message to read; 1 is the first."},
		"count": {"type": "integer", "minimum": 1, "maximum": READ_MAX_COUNT, "description": "How many messages to read."},
		"text_offset": {"type": "integer", "minimum": 0, "description": "Where to continue a long message (count=1 only)."},
	},
	"required": ["at", "count"],
}


# Reads only the caller's own conversation; the id comes from the context, never from arguments.
def reader_tool(
	session_id: str, branch_id: str | None = None, last: int | None = None, store: TranscriptStore | None = None
) -> CatalogTool:
	async def run(args: dict[str, Any]) -> str:
		try:
			at, count, offset = int(args["at"]), int(args["count"]), int(args.get("text_offset", 0))
		except (KeyError, TypeError, ValueError):
			return ToolFailure("at and count must be whole numbers.")
		return await asyncio.to_thread(
			read_conversation, store or get_store(), session_id, at, count, offset, branch_id=branch_id, last=last
		)

	description = "Read earlier messages of this conversation from BT's transcript, by position counted from the first message."
	return CatalogTool(READ_TOOL, description, READ_SCHEMA, False, run, ("at", "count"))


def catalog(
	ctx: ToolContext | None,
	client_tools: Sequence[dict[str, Any]],
	io: Callable[[], TurnIO],
	*,
	conversation_tool: bool = False,
) -> list[CatalogTool]:
	if ctx is None:
		return []
	load_builtins()
	reader = [reader_tool(ctx.session_id)] if conversation_tool else []
	return [registry_tool(s, ctx) for s in specs()] + reader + [_client_tool(t, io) for t in client_tools]


# A Mac turn's tools: only what the app offered. The app checks its grants again when each call runs.
def client_catalog(conv: Conversation, io: Callable[[], TurnIO]) -> list[CatalogTool]:
	return [_client_tool(t, io) for t in conv.client_tools]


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
	try:
		check_required(tool, args)  # or the owner is asked about a call that can only fail
	except MissingArguments as exc:
		return ToolFailure(exc)
	await APPROVALS.queue("mcp", tool.name, summarize(tool.name, args, tool.required), args)
	return f"Queued for the owner's approval. BT runs {tool.name} if the owner accepts."
