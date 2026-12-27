"""
One declaration site for every tool BT can call.

A tool is declared once with @tool and this renders it into whatever
shape the caller needs: Pipecat FunctionSchema objects for the voice pipeline,
OpenAI JSON for text
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from bt.library import MemoryStore, get_memory
from bt.skill_library import SkillLibrary, get_skills

if TYPE_CHECKING:
	from bt.llm.tool_catalog import CatalogTool
	from pipecat.adapters.schemas.function_schema import FunctionSchema
	from pipecat.services.llm_service import FunctionCallParams

log = logging.getLogger("bt.tools")

DEFAULT_TIMEOUT_SECS = 10.0
LOG_PREVIEW_CHARS = 120

ToolHandler = Callable[..., Awaitable[str]]
Reader = Callable[["ToolContext", Mapping[str, Any]], str]

@dataclass
class ToolContext:
	session_id: str
	memory: MemoryStore
	skills: SkillLibrary
	surface: str  # 'text' | 'voice'
	loaded_skills: set[str] = field(default_factory=set)  # their text, so one edited since is given again
	used: list[str] = field(default_factory=list)


# How BT checks a tool's change without making it again. Both return a revision of the record it changes.
@dataclass(frozen=True)
class Readback:
	current: Reader  # as it is now
	expected: Reader  # as it would be after the call; raises if the tool would refuse these arguments


@dataclass(frozen=True)
class ToolSpec:
	name: str
	description: str
	properties: dict[str, Any]  # JSON Schema properties block
	required: tuple[str, ...]
	handler: ToolHandler
	manifest: str | None
	timeout_secs: float
	# Outside agents on /mcp need the owner's approval; BT's own chats do not.
	needs_approval: bool = False
	readback: Readback | None = None


_REGISTRY: dict[str, ToolSpec] = {}


# Declares a tool and files it in the registry. Handlers take a ToolContext
# first, then keyword arguments matching `properties`, and return prose.
def tool(
	*,
	name: str,
	description: str,
	properties: dict[str, Any] | None = None,
	required: tuple[str, ...] = (),
	manifest: str | None = None,
	timeout_secs: float = DEFAULT_TIMEOUT_SECS,
	needs_approval: bool = False,
	readback: Readback | None = None,
) -> Callable[[ToolHandler], ToolHandler]:
	def decorator(handler: ToolHandler) -> ToolHandler:
		if name in _REGISTRY:
			raise ValueError(f"tool {name!r} is already registered")
		_REGISTRY[name] = ToolSpec(
			name=name,
			description=description,
			properties=properties or {},
			required=tuple(required),
			handler=handler,
			manifest=manifest,
			timeout_secs=timeout_secs,
			needs_approval=needs_approval,
			readback=readback,
		)
		return handler

	return decorator

def specs() -> list[ToolSpec]:
	return [_REGISTRY[name] for name in sorted(_REGISTRY)]

def load_builtins() -> None:
	from bt.tools import builtin  # noqa: F401

def default_context(session_id: str, surface: str) -> ToolContext:
	load_builtins()
	return ToolContext(
		session_id=session_id, memory=get_memory(), skills=get_skills(), surface=surface
	)

# What a tool said when it didn't work. Still prose for the model, but its caller can tell.
class ToolFailure(str):
	pass


# What a tool said, as prose the model can act on whether it worked or not.
async def run_tool(spec: ToolSpec, ctx: ToolContext, arguments: Mapping[str, Any]) -> str:
	try:
		return await call_tool(spec, ctx, arguments)
	except asyncio.TimeoutError:
		log.warning("tool %s timed out after %.1fs", spec.name, spec.timeout_secs)
		return ToolFailure(f"{spec.name} did not finish within {spec.timeout_secs:.0f} seconds.")
	except MissingArguments as exc:
		return ToolFailure(exc)
	except ValueError as exc:
		log.warning("tool %s rejected its arguments: %s", spec.name, exc)
		return ToolFailure(f"{spec.name} could not run: {exc}")
	except UnusableResult as exc:
		return ToolFailure(exc)
	except Exception as exc:
		log.exception("tool %s failed", spec.name)
		return ToolFailure(f"{spec.name} failed: {exc}")


class MissingArguments(ValueError):
	pass


class UnusableResult(Exception):
	pass


def check_required(spec: ToolSpec | CatalogTool, arguments: Mapping[str, Any]) -> None:
	missing = [key for key in spec.required if arguments.get(key) in (None, "")]
	if missing:
		log.warning("tool %s called without %s", spec.name, ", ".join(missing))
		raise MissingArguments(f"{spec.name} requires {_and_join(missing)}.")


# Raises whatever the tool raises. After anything but MissingArguments, it may have run.
async def call_tool(spec: ToolSpec, ctx: ToolContext, arguments: Mapping[str, Any]) -> str:
	check_required(spec, arguments)
	known = {key: value for key, value in arguments.items() if key in spec.properties}
	if len(known) != len(arguments):
		dropped = sorted(set(arguments) - set(known))
		log.warning("tool %s ignoring unknown arguments: %s", spec.name, ", ".join(dropped))

	started = time.monotonic()
	result = await asyncio.wait_for(spec.handler(ctx, **known), timeout=spec.timeout_secs)
	if not isinstance(result, str):
		log.error("tool %s returned %s, expected str", spec.name, type(result).__name__)
		raise UnusableResult(f"{spec.name} returned an unusable result.")

	ctx.used.append(spec.name)
	log.info(
		"tool %s(%s) -> %s [%.0fms]",
		spec.name,
		", ".join(f"{k}={v!r}" for k, v in known.items()),
		_preview(result),
		(time.monotonic() - started) * 1000,
	)
	return result

async def dispatch_call(name: str, raw_arguments: str | None, ctx: ToolContext) -> str:
	spec = _REGISTRY.get(name)
	if spec is None:
		log.warning("model called unknown tool %r", name)
		return ToolFailure(f"No tool named {name} is available.")

	try:
		arguments = json.loads(raw_arguments or "{}")
	except json.JSONDecodeError:
		log.warning("tool %s got invalid JSON arguments: %r", name, raw_arguments)
		return ToolFailure(f"Arguments for {name} were not valid JSON. Call it again with valid arguments.")

	if not isinstance(arguments, dict):
		return ToolFailure(f"Arguments for {name} must be an object.")
	return await run_tool(spec, ctx, arguments)


def _preview(text: str) -> str:
	flat = " ".join(text.split())
	return flat if len(flat) <= LOG_PREVIEW_CHARS else flat[:LOG_PREVIEW_CHARS] + "..."


def _and_join(items: list[str]) -> str:
	return items[0] if len(items) == 1 else ", ".join(items[:-1]) + f" and {items[-1]}"

def pipecat_tools() -> list[FunctionSchema]:
	load_builtins()
	return [_function_schema(spec) for spec in specs()]

def openai_tools() -> list[dict[str, Any]]:
	return [{"type": "function", "function": s.to_default_dict()} for s in pipecat_tools()]


def _function_schema(spec: ToolSpec) -> FunctionSchema:
	# The Mac companion ships without Pipecat, so only callers that need a schema load it.
	from pipecat.adapters.schemas.function_schema import FunctionSchema

	async def bridge(params: FunctionCallParams) -> None:
		ctx = params.app_resources
		if not isinstance(ctx, ToolContext):
			log.error("tool %s ran without a ToolContext in app_resources", spec.name)
			await params.result_callback(f"{spec.name} is not available right now.")
			return
		await params.result_callback(await run_tool(spec, ctx, dict(params.arguments)))

	bridge.__name__ = f"bt_tool_{spec.name}"
	return FunctionSchema(
		name=spec.name,
		description=spec.description,
		properties=spec.properties,
		required=list(spec.required),
		handler=bridge,
	)


# One sentence per tool for SOUL.md's capability section.
# the model imitates prompt formatting and its output
def manifest_lines() -> list[str]:
	load_builtins()
	return [spec.manifest for spec in specs() if spec.manifest]
