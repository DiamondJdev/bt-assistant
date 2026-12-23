import asyncio
import os
import functools

import pytest

from bt.action_runner import Operation
from bt.approvals import Answer, Approvals
from bt.transcript.store import TranscriptStore


# The repo runs coroutines with asyncio.run rather than a pytest plugin.
def sync(fn):
	@functools.wraps(fn)
	def run(*args, **kwargs):
		return asyncio.run(fn(*args, **kwargs))

	return run


@pytest.fixture
def store(tmp_path):
	db = TranscriptStore(str(tmp_path / 'bt.sqlite3'))
	yield db
	db.close()


@pytest.fixture
def sid(store):
	return store.new_session()


async def _pending_soon(approvals, count=1):
	for _ in range(100):
		if len(approvals.pending()) >= count:
			return approvals.pending()
		await asyncio.sleep(0.01)
	raise AssertionError('no pending request')


@sync
async def test_ask_waits_until_answered(store, sid):
	approvals = Approvals(store)
	waiter = asyncio.create_task(approvals.ask(sid, 'claude', 'Bash', 'Bash {"command": "ls"}'))
	[row] = await _pending_soon(approvals)
	assert (row.conversation_id, row.provider, row.kind, row.status) == (sid, 'claude', 'Bash', 'pending')
	assert approvals.answer(row.id, 'accept', None) is True
	assert await waiter == Answer('accept', None)
	assert store.get_request(row.id).status == 'resolved'
	assert store.get_request(row.id).decision == 'accept'


@sync
async def test_decline_carries_feedback(store, sid):
	approvals = Approvals(store)
	waiter = asyncio.create_task(approvals.ask(sid, 'claude', 'Bash', 'Bash'))
	[row] = await _pending_soon(approvals)
	approvals.answer(row.id, 'decline', 'use the other name')
	assert await waiter == Answer('decline', 'use the other name')


@sync
async def test_cancel_and_cancel_for_settle_as_cancelled(store, sid):
	approvals = Approvals(store)
	first = asyncio.create_task(approvals.ask(sid, 'claude', 'Bash', 'one'))
	[row] = await _pending_soon(approvals)
	approvals.answer(row.id, 'cancel', None)
	assert (await first).decision == 'cancel'
	assert store.get_request(row.id).status == 'cancelled'
	assert approvals.answer(row.id, 'accept', None) is False

	second = asyncio.create_task(approvals.ask(sid, 'claude', 'Bash', 'two'))
	[row2] = await _pending_soon(approvals)
	assert approvals.cancel_for(sid) == 1
	assert (await second).decision == 'cancel'
	assert store.get_request(row2.id).status == 'cancelled'


@sync
async def test_cancelled_waiter_settles_its_row(store, sid):
	approvals = Approvals(store)
	waiter = asyncio.create_task(approvals.ask(sid, 'claude', 'Bash', 'x'))
	[row] = await _pending_soon(approvals)
	waiter.cancel()
	with pytest.raises(asyncio.CancelledError):
		await waiter
	assert store.get_request(row.id).status == 'cancelled'
	assert approvals.pending() == []


@sync
async def test_accept_for_session_skips_the_next_ask(store, sid):
	approvals = Approvals(store)
	waiter = asyncio.create_task(approvals.ask(sid, 'claude', 'memory_write', 'x'))
	[row] = await _pending_soon(approvals)
	approvals.answer(row.id, 'accept_for_session', None)
	await waiter
	assert await approvals.ask(sid, 'claude', 'memory_write', 'y') == Answer('accept', None)
	assert approvals.pending() == []

	approvals.forget_session(sid)
	again = asyncio.create_task(approvals.ask(sid, 'claude', 'memory_write', 'z'))
	[row] = await _pending_soon(approvals)
	approvals.answer(row.id, 'accept', None)
	await again


@sync
async def test_decline_for_declines_the_oldest_with_feedback(store, sid):
	approvals = Approvals(store)
	waiter = asyncio.create_task(approvals.ask(sid, 'claude', 'Bash', 'x'))
	await _pending_soon(approvals)
	assert approvals.decline_for(sid, 'not now') is True
	assert await waiter == Answer('decline', 'not now')
	assert approvals.decline_for(sid, 'again') is False


@sync
async def test_listeners_see_request_and_resolved(store, sid):
	approvals = Approvals(store)
	seen = []
	stop = approvals.listen(lambda event, row: seen.append((event, row.id, row.status)))
	approvals.listen(lambda event, row: 1 / 0)  # a broken listener stops no one
	waiter = asyncio.create_task(approvals.ask(sid, 'claude', 'Bash', 'x'))
	[row] = await _pending_soon(approvals)
	approvals.answer(row.id, 'accept', None)
	await waiter
	assert seen == [('request', row.id, 'pending'), ('resolved', row.id, 'resolved')]
	stop()
	approvals.cancel_for(sid)
	assert len(seen) == 2


def _recording(ran):
	async def run(action):
		ran.append((action.kind, action.arguments))
		return 'Done.'

	return lambda kind: Operation(run)


@sync
async def test_queued_request_runs_on_accept(store):
	ran = []
	approvals = Approvals(store, _recording(ran))
	row = await approvals.queue('mcp', 'memory_write', 'memory_write {...}', {'name': 'a'})
	assert row.conversation_id is None and row.status == 'pending'
	assert 'arguments' not in row.wire()
	assert approvals.answer(row.id, 'accept', None) is True
	assert approvals.answer(row.id, 'accept', None) is False
	await approvals.actions.idle()
	assert ran == [('memory_write', {'name': 'a'})]


@sync
async def test_declined_queued_request_never_runs(store):
	ran = []
	approvals = Approvals(store, _recording(ran))
	row = await approvals.queue('mcp', 'memory_write', 's', {'name': 'a'})
	approvals.answer(row.id, 'decline', None)
	await approvals.actions.idle()
	assert ran == []


@sync
async def test_startup_expires_pending_requests(store, sid):
	approvals = Approvals(store)
	waiter = asyncio.create_task(approvals.ask(sid, 'claude', 'Bash', 'x'))
	[live] = await _pending_soon(approvals)
	queued = await approvals.queue('mcp', 'memory_write', 's', {'name': 'a'})
	waiter.cancel()
	await asyncio.gather(waiter, return_exceptions=True)
	# A crash leaves a live wait pending; simulate it by inserting one directly.
	store.add_request(live.__class__(**{**live.__dict__, 'id': 'crashed', 'status': 'pending'}))

	restarted = Approvals(store)
	assert restarted.expire_pending() == 1
	assert store.get_request('crashed').status == 'expired'
	assert [r.id for r in restarted.pending()] == [queued.id]


def test_accepted_queued_write_runs_in_a_fresh_process(tmp_path):
    # After a restart nothing has loaded the tool registry yet.
    import subprocess
    import sys
    script = f'''
import asyncio, os
os.environ['BT_MEMORY_DIR'] = {str(tmp_path / 'memory')!r}
os.environ['BT_MCP_TOKEN'] = 'a' * 40
from bt.approvals import Approvals
from bt.transcript.store import TranscriptStore
from bt.library import get_memory

async def go():
    approvals = Approvals(TranscriptStore({str(tmp_path / 'bt.sqlite3')!r}))
    row = await approvals.queue('mcp', 'memory_write', 's', {{'name': 'fresh-fact', 'description': 'D.', 'body': 'B.'}})
    approvals.answer(row.id, 'accept', None)
    await approvals.actions.idle()

asyncio.run(go())
print('written' if get_memory().read('fresh-fact') else 'lost')
'''
    out = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, cwd=os.path.dirname(os.path.dirname(__file__)))
    assert out.stdout.strip().endswith('written'), out.stderr[-500:]


@sync
async def test_cancel_during_a_slow_insert_leaves_no_pending_row(store, sid):
	import time

	class SlowStore:
		def __getattr__(self, name):
			return getattr(store, name)

		def add_request(self, row):
			time.sleep(0.1)
			store.add_request(row)

	approvals = Approvals(SlowStore())
	asking = asyncio.create_task(approvals.ask(sid, 'claude', 'Bash', 'Bash ls'))
	await asyncio.sleep(0.02)
	asking.cancel()
	await asyncio.gather(asking, return_exceptions=True)
	await asyncio.sleep(0.2)
	assert store.pending_requests() == []


@sync
async def test_remember_false_skips_the_session_cache(store, sid):
	approvals = Approvals(store)
	waiter = asyncio.create_task(approvals.ask(sid, 'codex', 'codex_command', 'ls', remember=False))
	[row] = await _pending_soon(approvals)
	approvals.answer(row.id, 'accept_for_session', None)
	assert await waiter == Answer('accept_for_session', None)
	second = asyncio.create_task(approvals.ask(sid, 'codex', 'codex_command', 'ls', remember=False))
	[again] = await _pending_soon(approvals)
	assert again.id != row.id
	approvals.answer(again.id, 'decline', None)
	assert (await second).decision == 'decline'
	# Nor was a grant written for a later remembering ask.
	third = asyncio.create_task(approvals.ask(sid, 'codex', 'codex_command', 'ls'))
	[last] = await _pending_soon(approvals)
	approvals.answer(last.id, 'accept', None)
	await third
