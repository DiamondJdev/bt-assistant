"""When a schedule runs: at a time of day on chosen weekdays, or every so many minutes.

Nothing here reads the clock or the database. Moments are seconds since 1970, as everywhere in the transcript.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

LEAST_MINUTES = 15
MOST_MINUTES = 366 * 24 * 60
LATEST_SECS = 3 * 3600  # a daily run this late is skipped
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_SETS = {(0, 1, 2, 3, 4, 5, 6): "Every day", (0, 1, 2, 3, 4): "Weekdays", (5, 6): "Weekends"}
_WORDS = {"daily": (0, 1, 2, 3, 4, 5, 6)} | {name.lower(): days for days, name in _SETS.items()}
_MINUTE = timedelta(minutes=1)


@dataclass(frozen=True)
class Daily:
	at: str  # HH:MM, on the clock in `zone`
	days: tuple[int, ...]  # 0 is Monday
	zone: str  # such as America/Chicago

	def __post_init__(self) -> None:
		if not (isinstance(self.at, str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", self.at)):
			raise ValueError("The time of day has to be HH:MM on a 24-hour clock, for example 07:00.")
		if not self.days or not set(self.days) <= set(range(7)):
			raise ValueError("It needs at least one day of the week.")
		object.__setattr__(self, "days", tuple(sorted(set(self.days))))
		try:
			ZoneInfo(self.zone or "/")
		except (LookupError, ValueError, OSError) as exc:
			raise ValueError(f"BT doesn't know the time zone {self.zone!r}. Use a name such as America/Chicago.") from exc

	def next_run(self, now: float, due: float | None = None) -> float:
		"""The first run after `now`."""
		today = datetime.fromtimestamp(now, ZoneInfo(self.zone)).date()
		# From yesterday, whose run a clock change can push past midnight.
		days = (today + timedelta(days=n) for n in range(-1, 9))
		return next(run for day in days if day.weekday() in self.days and (run := self._on(day)) > now)

	def still_starts(self, now: float) -> bool:
		"""Whether the newest run up to `now` is recent enough. Older ones that were missed don't count against it."""
		return self.next_run(now - LATEST_SECS) <= now

	def describe(self) -> str:
		names = [f"{DAYS[day]}s" for day in self.days]
		listed = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
		return f"{_SETS.get(self.days, listed)} at {_clock(time.fromisoformat(self.at))}, {self.zone}"

	def to_json(self) -> dict[str, Any]:
		return {"kind": "daily", "at": self.at, "days": list(self.days), "zone": self.zone}

	def _on(self, day: date) -> float:
		zone, wall = ZoneInfo(self.zone), datetime.combine(day, time.fromisoformat(self.at))
		# A time the clock change repeats means the first of the two, which is fold 0. One it skips doesn't come back
		# from UTC as it was, and the next minute that does is when the clock goes on.
		while (moment := wall.replace(tzinfo=zone).astimezone(timezone.utc)).astimezone(zone).replace(tzinfo=None, fold=0) != wall:
			wall += _MINUTE
		return moment.timestamp()


@dataclass(frozen=True)
class Every:
	minutes: int

	def __post_init__(self) -> None:
		if type(self.minutes) is not int:
			raise ValueError("The minutes have to be a whole number.")
		if self.minutes < LEAST_MINUTES:
			raise ValueError(f"A schedule can run every {LEAST_MINUTES} minutes at most.")
		if self.minutes > MOST_MINUTES:
			raise ValueError("A schedule has to run at least once a year.")

	def next_run(self, now: float, due: float | None = None) -> float:
		"""The first run after `now`, in step with the one that was due, or counted from now when there is none."""
		step = self.minutes * 60
		return now + step if due is None else due + ((now - due) // step + 1) * step

	def still_starts(self, now: float) -> bool:
		return True

	def describe(self) -> str:
		return f"Every {self.span()}"

	def span(self) -> str:
		if self.minutes % 60:
			return f"{self.minutes} minutes"
		return "hour" if self.minutes == 60 else f"{self.minutes // 60} hours"

	def to_json(self) -> dict[str, Any]:
		return {"kind": "every", "minutes": self.minutes}


Timing = Daily | Every


def from_json(saved: dict[str, Any]) -> Timing:
	if saved["kind"] == "every":
		return Every(saved["minutes"])
	return Daily(saved["at"], tuple(saved["days"]), saved["zone"])


def parse_days(words: str) -> tuple[int, ...]:
	"""Days as a person or a model writes them."""
	said = " ".join(words.lower().split())
	if said in _WORDS:
		return _WORDS[said]
	each = [word for word in re.split(r"[\s,]+", said) if word and word != "and"]
	days = [next((n for n, name in enumerate(DAYS) if len(word) > 2 and f"{name.lower()}s".startswith(word)), None) for word in each]
	if not days or None in days:
		raise ValueError("The days have to be every day, weekdays, weekends, or names such as mon, wed, fri.")
	return tuple(sorted({day for day in days if day is not None}))


def moment(at: float, zone: str) -> str:
	local = datetime.fromtimestamp(at, ZoneInfo(zone))
	return f"{local:%A, %B} {local.day} at {_clock(local.time())}"


def _clock(at: time) -> str:
	return f"{at.hour % 12 or 12}:{at:%M %p}"
