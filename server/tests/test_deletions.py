"""Deleting a conversation: everything that goes with it, everything that stays, and what has to stop first."""

import asyncio
import hashlib
import time

import pytest
from fastapi import HTTPException

from bt.approvals import Approvals
from bt.gateway import chat_ws, gateway
from bt.gateway import direct as direct_gateway
from bt.gateway.stopping import stop_work
from bt.llm.provider import TextDelta
from bt.llm.sessions import SESSIONS
from bt.tools import registry
from bt.transcript import actions, attachments, branches, changes, jobs
from bt.transcript.actions import Proposal
from bt.transcript.commands import Commands
from bt.transcript.direct import DirectError, DirectTurns, Fork
from bt.transcript.store import RequestRow, TranscriptStore
from fakes.job_rig import MAC, Rig, calls, hangs, script, sync
from test_actions import Ledger
from test_chat_ws import _install, client  # noqa: F401
from test_jobs import attach, ledger_tool  # noqa: F401


@pytest.fixture
def store(tmp_path):
	made = TranscriptStore(str(tmp_path / 'bt.db'))
	yield made
	made.close()


@pytest.fixture
def path(tmp_path):
	return str(tmp_path / 'jobs.db')


@pytest.fixture
def ledger(tmp_path):
	return Ledger(tmp_path / 'ledger.json')


def delete(store, sid, request=None):
	return Commands(store).run(MAC, request or f'delete-{sid}', 'delete_conversation', {'session_id': sid}).result


def rows(store):
	"""How many rows each table has, apart from the feed and receipts."""
	with store.transaction() as conn:
		names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'inbox_search%'")]
		return {n: conn.execute(f'SELECT COUNT(*) FROM {n}').fetchone()[0] for n in names if n not in ('feed', 'changes', 'command_receipts')}


def feed(store):
	with store.transaction() as conn:
		return {(e['kind'], e['id']): e for e in changes.page(conn, '', 0, limit=1000).entries}


def begin(store, sid, revision, text='hi', request=None, fork=None, files=()):
	return DirectTurns(store).begin(sid, request or f'{sid}-{text}', revision, 'claude', text, MAC, 'main', fork, files)


def _full_chat(store):
	"""A conversation with a row in every table it can have one in."""
	sid = store.new_session()
	direct = DirectTurns(store)
	first = begin(store, sid, 0, 'one')
	direct.finish(first.turn_id, 1, 'completed', 'reply', 'native-1')
	store.set_native_ref(sid, 'claude', 'native-1')
	attach(store, sid, first.turn_id, f'{sid}.txt', 'text/plain', b'marmalade')
	begin(store, sid, 0, 'one again', fork=Fork(None))  # a second version, and its turn is still open
	store.add_request(RequestRow(f'r-{sid}', sid, 'claude', 'bash', 'ls', 'pending', None, time.time()))
	with store.transaction() as conn:
		job = jobs.delegate(conn, sid, 'main', first.turn_id, 'Look', 'claude', None)
		jobs.cancel(conn, job['job_id'], 1)
	return sid


def test_a_deleted_conversation_leaves_nothing_behind(store):
	kept = _full_chat(store)
	before = rows(store)
	sid = _full_chat(store)
	same = {name for name, count in rows(store).items() if count == before[name]}
	assert same == {'pitches', 'actions', 'action_links', 'memory_edits', 'schedules'}
	held = {key: e['revision'] for key, e in feed(store).items() if sid in str(e['state'])}
	assert {kind for kind, _ in held} == {'branch', 'request', 'job'} and len(held) == 4  # two versions

	assert delete(store, sid) == {'session_id': sid}

	assert rows(store) == before
	assert [s['id'] for s in store.list_sessions()] == [kept]
	now = feed(store)
	for key, revision in held.items():  # an app drops only what a newer revision deletes
		assert now[key]['deleted'] and now[key]['revision'] > revision
	assert not any(e['deleted'] for key, e in now.items() if key not in held)


def test_a_repeat_gets_its_receipt_and_another_request_is_told_it_is_gone(store):
	sid = store.new_session()
	assert delete(store, sid) == delete(store, sid)
	with pytest.raises(DirectError) as gone:
		delete(store, sid, 'd2')
	assert gone.value.code == 'not_found'


def test_a_deleted_conversation_stays_deleted_when_the_database_opens_again(tmp_path):
	path = str(tmp_path / 'again.db')
	first = TranscriptStore(path)
	sid = _full_chat(first)
	delete(first, sid)
	before = feed(first)
	first.close()
	again = TranscriptStore(path)
	assert feed(again) == before and rows(again)['sessions'] == 0
	again.close()


def test_a_file_goes_only_when_no_other_conversation_has_it(store):
	sid = store.new_session()
	for name, data in (('own', b'only here'), ('shared', b'in both')):
		attach(store, sid, store.add_turn(sid, 'user', name).id, name, 'text/plain', data)
	last = store.add_turn(sid, 'bt', 'reply').id
	copied = Commands(store).run(MAC, 'f1', 'fork_conversation', {'session_id': sid, 'branch_id': 'main', 'turn_id': last}).result['session_id']
	store.add_turn(copied, 'user', 'more')
	other = store.new_session()
	attach(store, other, store.add_turn(other, 'user', 'x').id, 'other', 'text/plain', b'elsewhere')

	def there(data):
		return (store.attachments / hashlib.sha256(data).hexdigest()).exists()

	delete(store, copied)
	assert there(b'only here') and there(b'in both')
	delete(store, sid)
	assert not there(b'only here') and not there(b'in both') and there(b'elsewhere')


def test_a_copy_outlives_the_conversation_it_came_from(store):
	pitch = actions.propose(store, 'bt', 'Tidy', 'I can tidy.', [Proposal('ledger', {'n': 'a'}, 'Tidy a')])
	turn = store.history(pitch)[0].id
	copied = Commands(store).run(MAC, 'f1', 'fork_conversation', {'session_id': pitch, 'branch_id': 'main', 'turn_id': turn}).result['session_id']
	assert store.linked_actions(copied)
	delete(store, pitch)
	assert [t.text for t in store.history(copied)] == ['I can tidy.'] and store.linked_actions(copied) == []


def test_a_pitch_leaves_inbox_with_its_undecided_actions(store):
	pitch = actions.propose(store, 'bt', 'Tidy', 'I can tidy.', [Proposal('ledger', {'n': 'a'}, 'Tidy a')])
	[action] = actions.in_state(store, 'proposed')
	delete(store, pitch)
	now = feed(store)
	assert now[('pitch', pitch)]['deleted'] and now[('action', action.id)]['deleted']
	with pytest.raises(DirectError) as gone:
		Commands(store).run(MAC, 'd2', 'decide', {'decision': 'approve', 'actions': [{'action_id': action.id, 'revision': 1}]})
	assert gone.value.code == 'not_found'


def _pitch_in(store, state):
	pitch = actions.propose(store, 'bt', 'Tidy', 'I can tidy.', [Proposal('ledger', {'n': 'a'}, 'Tidy a')])
	[action] = actions.in_state(store, 'proposed')
	with store.transaction() as conn:
		for step in ('approved', 'running', state)[: 2 if state == 'running' else 3]:
			actions.move(conn, action.id, step)
	return pitch


def test_a_change_being_made_is_not_deleted_under_it(store):
	pitch = _pitch_in(store, 'running')
	before = rows(store)
	with pytest.raises(DirectError) as refused:
		delete(store, pitch)
	assert refused.value.code == 'busy' and rows(store) == before


@pytest.mark.parametrize('state', ['uncertain', 'succeeded', 'failed'])
def test_a_change_that_is_over_does_not_hold_up_deletion(store, state):
	delete(store, _pitch_in(store, state))
	assert rows(store)['actions'] == 0


def test_a_job_that_was_not_stopped_refuses(store):
	sid = store.new_session()
	turn = store.add_turn(sid, 'user', 'hi').id
	with store.transaction() as conn:
		jobs.delegate(conn, sid, 'main', turn, 'Look', 'claude', None)
	with pytest.raises(DirectError) as refused:
		delete(store, sid)
	assert refused.value.code == 'busy' and rows(store)['jobs'] == 1


# -- what has to stop first --


@sync
async def test_a_running_job_is_cancelled_first(path, ledger):
	async with Rig(path, ledger, claude=[hangs]) as rig:
		sid = rig.chat('Hi')
		rig.delegate(sid)
		await rig.until(lambda: rig.providers['claude'].turns)
		await stop_work(rig.store, sid)
		delete(rig.store, sid)
		await rig.quiet()
		assert rig.providers['claude'].sessions[0].closed and rows(rig.store)['jobs'] == 0


@sync
async def test_a_job_waiting_for_the_owner_is_cancelled_and_its_pitch_stays_as_a_record(path, ledger):
	async with Rig(path, ledger) as rig:
		script(rig, calls(rig, ('ledger', {'n': 'a'})))
		sid = rig.chat('Hi')
		await rig.reaches(rig.delegate(sid), 'paused')
		await stop_work(rig.store, sid)
		delete(rig.store, sid)
		await rig.quiet()
		[action] = rig.actions('declined')
		assert ledger.effects == [] and feed(rig.store)[('action', action.id)]['state']['outcome'] == jobs.CANCELLED


@sync
async def test_the_question_of_another_chats_job_cannot_be_deleted_from_under_it(path, ledger):
	async with Rig(path, ledger) as rig:
		script(rig, calls(rig, ('ledger', {'n': 'a'})))
		job = rig.delegate(rig.chat('Hi'))
		await rig.reaches(job, 'paused')
		[action] = rig.actions('proposed')
		await stop_work(rig.store, action.pitch_id)
		with pytest.raises(DirectError) as refused:
			delete(rig.store, action.pitch_id)
		assert refused.value.code == 'invalid' and 'Inbox' in str(refused.value)
		assert rig.job(job)['state'] == 'paused'
		rig.cancel(job)
		await rig.quiet()
		delete(rig.store, action.pitch_id, 'd2')
		assert rows(rig.store)['actions'] == 0


@sync
async def test_other_jobs_go_on_when_one_disappears_while_it_runs(path, ledger):
	async with Rig(path, ledger, claude=[hangs]) as rig:
		job = rig.delegate(rig.chat('Hi'))
		await rig.until(lambda: rig.providers['claude'].turns)
		with rig.store.transaction() as conn:
			conn.execute('DELETE FROM jobs WHERE id = ?', (job,))
		rig.runner.kick()  # must not raise
		await rig.until(lambda: not rig.runner._tasks)


@sync
async def test_the_holder_of_a_conversation_is_stopped(store):
	sid = store.new_session()
	ended = []

	async def replying():
		with store.conversation(sid):
			try:
				await asyncio.Event().wait()
			finally:
				ended.append(True)

	task = asyncio.create_task(replying())
	await asyncio.sleep(0)
	await stop_work(store, sid)
	assert ended and task.cancelled()
	delete(store, sid)


@sync
async def test_nothing_is_stopped_while_a_change_is_being_made(store):
	pitch = _pitch_in(store, 'running')
	turn = store.history(pitch)[0].id
	with store.transaction() as conn:
		job = jobs.delegate(conn, pitch, 'main', turn, 'Look', 'claude', None)['job_id']
	await stop_work(store, pitch)
	with store.transaction() as conn:
		assert jobs.find(conn, job).state == 'queued'


@sync
async def test_a_deletion_that_will_be_refused_stops_nothing(path, ledger):
	async with Rig(path, ledger) as rig:
		script(rig, calls(rig, ('ledger', {'n': 'a'})))
		await rig.reaches(rig.delegate(rig.chat('Hi')), 'paused')
		[action] = rig.actions('proposed')
		pitch = action.pitch_id
		turn = rig.store.history(pitch)[0].id
		with rig.store.transaction() as conn:
			own = jobs.delegate(conn, pitch, 'main', turn, 'Look', 'claude', MAC)['job_id']

		async def replying():
			with rig.store.conversation(pitch):
				await asyncio.Event().wait()

		reply = asyncio.create_task(replying())
		await asyncio.sleep(0)
		await stop_work(rig.store, pitch)
		assert not reply.cancelling() and not rig.job(own)['cancel_requested']
		reply.cancel()


@sync
async def test_stopping_gives_up_in_time_to_answer(store, monkeypatch):
	monkeypatch.setattr('bt.gateway.stopping.STOP_SECS', 0.05)
	sid = store.new_session()
	lease = store.conversation(sid)
	await asyncio.to_thread(lease.__enter__)  # no task to cancel
	await stop_work(store, sid)
	with pytest.raises(DirectError) as refused:
		delete(store, sid)
	assert refused.value.code == 'busy' and rows(store)['sessions'] == 1
	await asyncio.to_thread(lease.__exit__, None, None, None)
	delete(store, sid, 'd2')
	await stop_work(store, 'gone')


@sync
async def test_an_uncertain_action_that_is_deleted_is_not_looked_up_forever(store, ledger):
	looked = []

	async def lookup(action):
		looked.append(action.id)
		return None if len(looked) == 1 else True

	pitch = _pitch_in(store, 'uncertain')
	approvals = Approvals(store, lambda kind: ledger.operation(lookup=lookup))
	approvals.actions.recover()
	delete(store, pitch)
	approvals.actions.kick()
	await approvals.actions.idle()
	assert looked == [] and approvals.actions._unsettled == ()


@sync
async def test_clients_hear_that_a_deleted_agent_call_is_over(store, ledger):
	approvals = Approvals(store, lambda kind: ledger.operation())
	approvals.start()
	row = await approvals.queue('mcp', 'ledger', 'Write a', {'n': 'a'})
	heard = []
	approvals.listen(lambda event, row: heard.append((event, row.id, row.status)))
	delete(store, actions.get(store, row.id).pitch_id)
	await asyncio.sleep(0.02)
	assert heard == [('resolved', row.id, 'cancelled')] and approvals.pending() == []
	await approvals.stop()


# -- over the socket --


def _delete_frame(sid):
	return {'v': 2, 'type': 'command', 'request_id': 'd1', 'name': 'delete_conversation', 'args': {'session_id': sid}}


def test_deleting_over_the_socket_stops_the_reply_and_closes_its_session(client, monkeypatch):  # noqa: F811
	monkeypatch.setattr(direct_gateway, 'get_store', lambda: gateway.store)
	monkeypatch.setattr('bt.llm.sessions.get_store', lambda: gateway.store)

	async def slow(turn, io):
		yield TextDelta('m', 0, 'Thinking')
		await asyncio.Event().wait()

	provider = _install(monkeypatch, slow)
	with client.websocket_connect('/chat/ws') as chat, client.websocket_connect('/runtime/v1/ws') as mac:
		sid = chat.receive_json()['session_id']
		chat.send_json({'type': 'message', 'text': 'Hi'})
		assert chat.receive_json() == {'type': 'delta', 'text': 'Thinking'}
		mac.send_json({'v': 2, 'type': 'hello', 'profile_id': MAC})
		mac.receive_json()
		mac.send_json(_delete_frame(sid))
		assert mac.receive_json()['result'] == {'session_id': sid}
		assert chat.receive_json() == {'type': 'error', 'message': chat_ws.STOPPED}
		assert provider.sessions[0].closed and sid not in SESSIONS._live
		chat.send_json({'type': 'message', 'text': 'Still there?'})
		assert chat.receive_json() == {'type': 'error', 'message': 'Conversation not found'}
	assert client.get('/history', params={'session_id': sid}).status_code == 404


@sync
async def test_a_plain_request_hears_that_its_reply_was_stopped(store, monkeypatch):
	monkeypatch.setattr(gateway, 'store', store)
	monkeypatch.setattr(gateway.turns, 'answer_turn', lambda *a, **k: asyncio.Event().wait())
	sid = store.new_session()
	asked = asyncio.create_task(gateway.chat(gateway.ChatRequest(text='Hi', session_id=sid)))
	while not store.is_leased(sid):
		await asyncio.sleep(0)
	await stop_work(store, sid)
	with pytest.raises(HTTPException) as stopped:
		await asked
	assert (stopped.value.status_code, stopped.value.detail) == (409, chat_ws.STOPPED)


def test_no_model_has_a_tool_that_deletes_a_conversation():
	registry.load_builtins()
	named = [s.name for s in registry.specs()]
	assert named and not [n for n in named if 'delete' in n and n != 'propose_skill_deletion']
	assert not [n for n in named if 'conversation' in n or 'chat' in n]
