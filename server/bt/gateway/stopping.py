"""Stops what BT is doing in a conversation, so it can be deleted."""

from __future__ import annotations

import asyncio
import logging

from bt.llm.sessions import SESSIONS
from bt.transcript import deletions, jobs
from bt.transcript.store import TranscriptStore

log = logging.getLogger("bt.gateway")

# The Mac app gives up on an answer after 15 seconds.
STOP_SECS = 10.0
CHECK_SECS = 0.05


async def stop_work(store: TranscriptStore, session_id: str) -> None:
	"""Ends its reply and its jobs, unless the deletion will be refused anyway. It also refuses if they don't end in time."""
	try:
		async with asyncio.timeout(STOP_SECS):
			while True:
				jobs_left = await asyncio.to_thread(_cancel_jobs, store, session_id)
				if jobs_left is None:
					return
				if not (_cancel_reply(store, session_id) or jobs_left):
					break
				await asyncio.sleep(CHECK_SECS)
			await SESSIONS.discard(session_id, forget_ref=False)
	except TimeoutError:
		log.warning("a conversation's work didn't stop in time")


def _cancel_reply(store: TranscriptStore, session_id: str) -> bool:
	"""Whether a reply was still going."""
	holder = store.holder(session_id)
	if holder and not holder.cancelling():
		holder.cancel()
	return store.is_leased(session_id)


def _cancel_jobs(store: TranscriptStore, session_id: str) -> bool | None:
	"""Whether a job was still open. None when nothing should stop, since the deletion will be refused."""
	with store.transaction() as conn:
		if deletions.refusal(conn, session_id):
			return None
		still = False
		for (job_id,) in conn.execute("SELECT id FROM jobs WHERE session_id = ?", (session_id,)).fetchall():
			job = jobs.find(conn, job_id)
			if job.state not in jobs.OPEN:
				continue
			# One that needs review stays until it's cancelled again: BT can't tell whether its change happened.
			if not job.cancel_requested or job.state == "needs_review":
				jobs.cancel(conn, job_id, job.revision)
			still = True
		return still
