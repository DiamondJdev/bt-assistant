"""Schedules BT writes for the owner, which start once they accept them in Inbox, and what BT may do with the ones there are."""

from __future__ import annotations

import os
import sqlite3
import time
from zoneinfo import ZoneInfo

from bt.action_runner import NotDone, Operation
from bt.config import get_config
from bt.skill_drafts import REPLACED, ask
from bt.transcript import jobs, pitches, schedules
from bt.transcript.actions import Action, Proposal
from bt.transcript.direct import DirectError
from bt.transcript.schedule_timing import Daily, Every, Timing, from_json, moment, parse_days
from bt.transcript.schedules import ABSENT, Definition, Schedule
from bt.transcript.store import get_store

KIND = "save_schedule"
LONGEST = {"name": 80, "instruction": 16_000, "posts_when": 2_000}
STATES = ("on", "paused", "deleted")
EVERY_DAY = "every day"


def draft(
	conn: sqlite3.Connection, session_id: str, name: str, instruction: str, posts_when: str, at: str = "", days: str = "",
	every_minutes: int = 0, time_zone: str = "",
) -> str:
	"""Call inside a transaction. Asks the owner to accept a schedule, or a change to one, and returns what to tell the model."""
	words = {"name": name, "instruction": instruction, "posts_when": posts_when}
	words = {each: _text(each, said) for each, said in words.items()}
	timing = _timing(at, days, every_minutes, time_zone)
	old = schedules.named(conn, words["name"])
	wanted = Definition(**words, provider=get_config().provider, timing=timing)
	if old:  # the one the owner chose, or was given, when it was new
		wanted = Definition(old.definition.name, wanted.instruction, wanted.posts_when, old.definition.provider, timing)
	arguments = {
		"name": wanted.name, "instruction": wanted.instruction, "posts_when": wanted.posts_when, "provider": wanted.provider,
		"timing": timing.to_json(), "when": timing.describe(), "starts": _starts(old, timing, time.time()),
	}
	summary = f"{'Change' if old else 'Start'} the schedule {wanted.name}"
	proposal = Proposal(KIND, arguments, summary, source_revision=_revision(old))
	intro = f"I drafted {'a change to the schedule' if old else 'a schedule,'} {wanted.name}. Nothing changes until you accept it."
	title = f"{'Change a' if old else 'New'} schedule: {wanted.name}"
	here = ask(conn, session_id, proposal, title, f"{intro}\n\n{pitches.schedule_text(arguments)}", REPLACED)
	return f"Drafted the schedule {wanted.name}. It's in {here}, and nothing changes until the owner accepts it there."


def _text(name: str, said: str) -> str:
	text = said.strip() if isinstance(said, str) else ""
	if name == "name":
		text = " ".join(text.split())
	if not text or len(text) > LONGEST[name]:
		raise ValueError(f"{name} has to be text, of at most {LONGEST[name]:,} characters.")
	return text


def _timing(at: str, days: str, every_minutes: int, time_zone: str) -> Timing:
	if at and every_minutes:
		raise ValueError("Give either at or every_minutes, not both.")
	if at:
		return Daily(at, parse_days(days or EVERY_DAY), time_zone or server_zone())
	if not every_minutes:
		raise ValueError("Say when it runs: at for a time of day, or every_minutes for an interval.")
	if days:
		raise ValueError("days only goes with at, a time of day.")
	return Every(every_minutes)


def server_zone() -> str:
	linked = os.path.realpath("/etc/localtime").partition("zoneinfo/")[2]
	for zone in (os.environ.get("TZ", "").removeprefix(":"), linked):
		try:
			return ZoneInfo(zone).key
		except (LookupError, ValueError, OSError):
			pass  # unset, or written in a form that only the C library reads
	return "UTC"


def _next(timing: Timing, at: float) -> str:
	return moment(at, timing.zone if isinstance(timing, Daily) else server_zone())


def _starts(old: Schedule | None, timing: Timing, now: float) -> str:
	replaces = f"It replaces the {old.definition.name} schedule you have now. " if old else ""
	if old and old.paused:
		return f"{replaces}That one is paused, and it stays paused."
	if old and old.definition.timing == timing:
		return f"{replaces}Its next run stays when it was."
	if isinstance(timing, Every):
		span = timing.span()
		return f"{replaces}It first runs {'an hour' if span == 'hour' else span} after you accept it."
	return f"{replaces}If you accept it now, it first runs {_next(timing, timing.next_run(now))}."


def _revision(schedule: Schedule | None) -> str:
	return schedule.definition.revision() if schedule else ABSENT


def _definition(action: Action) -> Definition:
	words = (action.arguments[each] for each in ("name", "instruction", "posts_when", "provider"))
	return Definition(*words, timing=from_json(action.arguments["timing"]))


# Checked and saved in one transaction, and not offered again when it's stale: the owner read what it would replace.
async def _save(action: Action) -> str:
	wanted = _definition(action)
	with get_store().transaction() as conn:
		now = schedules.named(conn, wanted.name)
		if now is None or now.definition != wanted:
			if why := _stale(action, now):
				raise NotDone(why)
			schedules.accept(conn, action.id, wanted, time.time())
		saved = schedules.named(conn, wanted.name)
	return "It stays paused." if saved.paused else f"It next runs {_next(wanted.timing, saved.next_run)}."


def _stale(action: Action, now: Schedule | None) -> str | None:
	name = action.arguments["name"]
	if _revision(now) == action.source_revision:
		return None
	if now is None:
		return f"The schedule {name} was deleted after BT wrote this change. Ask BT for a new one."
	if action.source_revision == ABSENT:
		return f"You have a schedule named {now.definition.name} now, and this draft would replace it. Ask BT to change that one instead."
	return f"The schedule {name} has changed since BT wrote this. Ask BT for a new version."


async def _saved(action: Action) -> bool | None:
	with get_store().transaction() as conn:
		now = _revision(schedules.named(conn, action.arguments["name"]))
	if now == _definition(action).revision():
		return True
	return False if now == action.source_revision else None


OPERATION = Operation(_save, lambda: None if get_config().tools_enabled else "BT's tools are turned off.", lookup=_saved)


# -- the ones there are --


def set_state(conn: sqlite3.Connection, name: str, state: str) -> str:
	"""Call inside a transaction. Turns a schedule on, pauses it or deletes it, and returns what to tell the model."""
	_check_state(state)
	before = _existing(conn, name)
	after = schedules.set_state(conn, name, state, time.time())
	if after and not after.paused:
		return f"{after.definition.name} is on. It next runs {_next(after.definition.timing, after.next_run)}."
	return f"{before.definition.name} is {state}."


def _check_state(state: str) -> None:
	if state not in STATES:
		raise ValueError(f"state has to be {', '.join(STATES[:-1])} or {STATES[-1]}.")


def _existing(conn: sqlite3.Connection, name: str) -> Schedule:
	found = schedules.named(conn, name)
	if found is None:
		raise ValueError(f"There is no schedule named {name}. list_schedules shows the ones there are.")
	return found


def standing(name: str) -> str:
	"""A revision of what set_state changes, and of what it would change it on."""
	with get_store().transaction() as conn:
		found = schedules.named(conn, name)
	return _standing(found.definition, found.paused) if found else ABSENT


def standing_after(name: str, state: str) -> str:
	_check_state(state)
	if state == "deleted":
		return ABSENT
	with get_store().transaction() as conn:
		return _standing(_existing(conn, name).definition, state == "paused")


def _standing(definition: Definition, paused: bool) -> str:
	return f"{definition.revision()} {'paused' if paused else 'on'}"


def describe_all(conn: sqlite3.Connection) -> str:
	found = schedules.listed(conn)
	if not found:
		return "There are no schedules."
	return "\n\n".join(_describe(conn, each) for each in found)


def _describe(conn: sqlite3.Connection, schedule: Schedule) -> str:
	wanted = schedule.definition
	state = "Paused." if schedule.paused else f"On. Next run {_next(wanted.timing, schedule.next_run)}."
	return "\n".join([
		f"{wanted.name}: {wanted.timing.describe()}. {state}", f"What it does: {wanted.instruction}", f"When it posts: {wanted.posts_when}",
		_last_run(conn, schedule.last_job_id),
	])


def _last_run(conn: sqlite3.Connection, job_id: str | None) -> str:
	try:
		job = jobs.find(conn, job_id) if job_id else None
	except DirectError:
		job = None
	if job is None:
		return "It hasn't run yet."
	match job.state:
		case "completed":
			return f"Its last run {'stayed silent' if job.silent else 'posted in Inbox'}. {job.outcome}"
		case "failed":
			return f"Its last run failed. {job.outcome}"
		case "cancelled":
			return "Its last run was cancelled."
		case "paused":
			return f"Its last run is waiting. {job.reason}"
	return "Its last run hasn't finished."
