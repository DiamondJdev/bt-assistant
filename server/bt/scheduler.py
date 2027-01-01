"""Starts the schedules that are due. transcript/schedules.py holds them, and bt/job_runner.py runs what this starts."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable

from bt.transcript import schedules
from bt.transcript.store import TranscriptStore, get_store

log = logging.getLogger("bt.schedules")

LOOK_SECS = 30.0


# Database calls here are not moved to a thread, as in job_runner.py.
class Scheduler:
	def __init__(
		self, store: Callable[[], TranscriptStore] = get_store, clock: Callable[[], float] = time.time, look_secs: float = LOOK_SECS
	) -> None:
		self._store = store
		self._clock = clock
		self._look_secs = look_secs
		self._task: asyncio.Task | None = None

	def start(self) -> None:
		self.look()
		self._task = asyncio.get_running_loop().create_task(self._keep_looking())

	async def stop(self) -> None:
		if self._task:
			self._task.cancel()
			await asyncio.gather(self._task, return_exceptions=True)
			self._task = None

	async def _keep_looking(self) -> None:
		while True:
			await asyncio.sleep(self._look_secs)
			self.look()

	def look(self) -> None:
		"""Each start is saved with the schedule's next run, so a crash can't lose one or start it twice."""
		try:
			store, now = self._store(), self._clock()
			waiting = schedules.due(store, now)
		except Exception as exc:
			log.warning("schedules not read error_type=%s", type(exc).__name__)
			return
		for schedule_id in waiting:
			try:
				with store.transaction() as conn:
					schedules.run_due(conn, schedule_id, now)
			except Exception as exc:
				# One schedule's trouble must not hold up the rest.
				log.warning("schedule not started id=%s error_type=%s", schedule_id, type(exc).__name__)


SCHEDULER = Scheduler(lambda: get_store())
