"""What a signed-in provider can do on this host and how much of its subscription is used, as far as it says.

One record per host, profile, provider and CLI version. The Mac's runtime sends its own to the app and Firefly
serves its own over HTTP; the two are never merged. None and "unknown" mean nobody said.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field, replace
from typing import Any, Literal, Protocol

from bt.config import get_config
from bt.llm import claude_models
from bt.llm.status import CHECK_FAILED, CODEX_CHECK_FAILED, ProviderStatus

log = logging.getLogger("bt.llm.capabilities")

CURRENT_SECS = 300  # the same in ProviderCapabilities.swift
RETRY_SECS = 30
# The Mac asks for the record before each message, so a slow read can't hold it up for longer.
READ_WAIT_SECS = 1.0
Support = Literal["supported", "unsupported", "unknown"]
UsageStatus = Literal["current", "stale", "unavailable"]


@dataclass(frozen=True)
class Model:
	id: str
	name: str
	default: bool = False
	efforts: tuple[str, ...] | None = None  # empty when it's known to have none
	default_effort: str | None = None
	input_types: tuple[str, ...] | None = None
	context: int | None = None  # tokens
	file_limits: dict[str, int] | None = None  # bytes, by input type
	auto: bool | None = None  # whether it can run in the CLI's auto mode
	native: str | None = None  # the name turns report it by, when `id` is an alias; never sent
	image_tokens: int | None = None  # the most one image can cost; without it the model gets no images; never sent
	summaries: bool = False  # known to send reasoning summaries when asked; never sent

	def wire(self) -> dict[str, Any]:
		return {k: v for k, v in asdict(self).items() if k not in ("native", "image_tokens", "summaries")}


@dataclass(frozen=True)
class Controls:
	compaction: Support = "unknown"
	reasoning_summary: Support = "unknown"


@dataclass(frozen=True)
class Reading:
	limit_id: str
	window: str  # the provider's own name for it
	window_minutes: int | None
	used_percent: float | None
	resets_at: float | None
	source: Literal["account", "session"]  # asked for, or reported while a turn ran
	checked_at: float

	def wire(self, now: float) -> dict[str, Any]:
		return asdict(self) | {"status": usage_status(self, now)}


def usage_status(reading: Reading | None, now: float) -> UsageStatus:
	if reading is None:
		return "unavailable"
	reset = reading.resets_at is not None and reading.resets_at <= now
	return "stale" if reset or abs(now - reading.checked_at) >= CURRENT_SECS else "current"


def _same_window(held: Reading, reading: Reading) -> bool:
	if held.resets_at is not None:
		return held.resets_at > reading.checked_at and reading.resets_at in (None, held.resets_at)
	# It ends within its own length, whenever it began.
	ends = held.checked_at + (held.window_minutes or 0) * 60
	return ends > reading.checked_at and (reading.resets_at is None or reading.resets_at <= ends)


def number(value: Any) -> float | None:
	"""A usable amount from a provider, or None. Zero counts."""
	if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
		return None
	return float(value)


class Observed:
	"""What one provider has said about the account signed in now. Kept in memory only."""

	def __init__(self, read: Callable[[], Awaitable[bool]] | None = None):
		self._read = read  # asks the provider without running a turn, where it can be asked; False if it didn't say
		self._read_at: float | None = None
		self._read_ok = False
		self._reading: asyncio.Task[None] | None = None
		self._account: int | None = None
		self._readings: dict[tuple[str, str], Reading] = {}
		self.windows: dict[str, int] = {}  # context windows turns reported, by model
		self.drops = 0  # goes up on clear(), so an answer to an older question can be ignored

	@property
	def usage(self) -> tuple[Reading, ...]:
		return tuple(self._readings.values())

	def record(self, *readings: Reading) -> None:
		for reading in readings:
			key = (reading.limit_id, reading.window)
			held = self._readings.get(key)
			if held and reading.checked_at <= held.checked_at <= time.time():  # later than now: the clock was set back
				continue
			if held and reading.used_percent is None and held.used_percent is not None and _same_window(held, reading):
				reading = replace(held, resets_at=held.resets_at or reading.resets_at)  # most of Claude's updates
			self._readings = {**self._readings, key: reading}

	def record_all(self, readings: list[Reading], asked_at: float) -> None:
		"""Every limit the account has. One that's missing is gone, unless it was reported since."""
		named = {(r.limit_id, r.window) for r in readings}
		self._readings = {k: r for k, r in self._readings.items() if k in named or r.checked_at >= asked_at}
		self.record(*readings)

	def note_window(self, model: str | None, tokens: Any) -> None:
		if model and (size := number(tokens)):
			self.windows = {**self.windows, model: int(size)}

	def clear(self) -> None:
		self._readings, self.windows, self._read_at = {}, {}, None
		self.drops += 1

	def belongs_to(self, account: int | None) -> None:
		"""Drops what another account left. None means the check couldn't tell."""
		if account is None:
			return
		if self._account not in (None, account):
			self.clear()
		self._account = account

	async def refresh(self, force: bool = False) -> None:
		if self._read is None:
			return
		if force and self._reading:
			await asyncio.wait({self._reading})  # it may have begun before what the caller wants to know
		if self._reading is None and (force or self._is_due()):
			self._read_at, self._read_ok = time.time(), False
			self._reading = asyncio.create_task(self._run(self._read))
		if self._reading and (force or not self._readings):  # what's known can be shown while the read runs
			await asyncio.wait({self._reading}, timeout=None if force else READ_WAIT_SECS)

	def _is_due(self) -> bool:
		if self._read_at is None:
			return True
		# Wall clock, because the other one stops while a Mac sleeps. It can also be set back.
		return not 0 <= time.time() - self._read_at < (CURRENT_SECS if self._read_ok else RETRY_SECS)

	async def _run(self, read: Callable[[], Awaitable[bool]]) -> None:
		try:
			self._read_ok = await read()
		except Exception as error:
			log.warning("usage read failed error_type=%s", type(error).__name__)
		finally:
			self._reading = None


class Subscription(Protocol):
	key: str
	controls: Controls  # set by models()
	observed: Observed

	async def models(self) -> list[Model]: ...
	async def status(self) -> ProviderStatus: ...


@dataclass(frozen=True)
class Capabilities:
	host: Literal["mac", "firefly"]
	profile: str
	provider: str
	version: str | None
	models: tuple[Model, ...] | None
	controls: Controls = field(default_factory=Controls)
	usage: tuple[Reading, ...] = ()

	def wire(self) -> dict[str, Any]:
		now = time.time()
		return asdict(self) | {
			"models": None if self.models is None else [m.wire() for m in self.models],
			"usage": [r.wire(now) for r in self.usage],
		}


# What each CLI version and account listed. Listing Claude's models starts its CLI.
_LISTED: dict[tuple[str, str | None, str | None, int | None], tuple[tuple[Model, ...], Controls]] = {}
_LISTING: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


async def _listed(provider: Subscription, status: ProviderStatus) -> tuple[tuple[Model, ...] | None, Controls]:
	key = (provider.key, status.version, status.account_label, status.account)
	async with _LISTING[provider.key]:
		if key not in _LISTED:
			try:
				_LISTED[key] = (tuple(await provider.models()), provider.controls)
			except Exception as error:
				log.warning("model list failed provider=%s error_type=%s", provider.key, type(error).__name__)
				return None, Controls()
		listed, controls = _LISTED[key]
	if provider.key == "claude":
		listed = claude_models.applied(listed)  # not cached: the server can send a new list any time
	windows = provider.observed.windows  # turns report the size of models whose list doesn't
	return tuple(replace(m, context=m.context or windows.get(m.native or m.id)) for m in listed), controls


async def models(provider: Subscription, status: ProviderStatus) -> tuple[Model, ...] | None:
	return (await _listed(provider, status))[0]


async def controls(provider: Subscription, status: ProviderStatus) -> Controls:
	return (await _listed(provider, status))[1]


async def report(provider: Subscription, status: ProviderStatus, refresh: bool = False) -> Capabilities | None:
	"""The provider's record, or None while nobody is known to be signed in."""
	observed = provider.observed
	if not status.signed_in:
		if status.message not in (CHECK_FAILED, CODEX_CHECK_FAILED):  # those don't say whether anyone is
			observed.clear()
		return None
	observed.belongs_to(status.account)
	listed, controls = await _listed(provider, status)
	await observed.refresh(force=refresh)
	cfg = get_config()
	return Capabilities(
		"mac" if cfg.direct else "firefly", cfg.profile, provider.key, status.version, listed, controls, observed.usage,
	)


async def answer(provider: Subscription, refresh: bool = False) -> dict[str, Any]:
	"""The provider's status and record, as the Mac's runtime and Firefly both send them."""
	status = await provider.status()
	found = await report(provider, status, refresh)
	return {"provider": status.wire(), "capabilities": found.wire() if found else None}
