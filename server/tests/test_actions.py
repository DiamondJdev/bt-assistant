import asyncio
import json
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bt import approvals, config
from bt.action_runner import ActionRunner, NotDone, Operation
from bt.approvals import Approvals
from bt.gateway import chat_ws, gateway
from bt.library import get_memory
from bt.transcript import actions, changes
from bt.transcript.actions import Proposal, StaleActions
from bt.transcript.commands import Commands
from bt.transcript.direct import DirectError, DirectTurns
from bt.transcript.store import RequestRow, TranscriptStore

MAC = 'mac-dev'


class Ledger:
	"""A disposable destination in a file, so it outlives BT's process. Each entry is one real effect."""

	def __init__(self, path: Path):
		self.path = path
		self.crash_on = None  # 'before' or 'after' the effect: BT dies there and never hears back
		self.crash_arg = None
		self.refusal = None
		self.source = None
		self.on_run = lambda action: None

	@property
	def effects(self):
		return json.loads(self.path.read_text()) if self.path.exists() else []

	async def _stop(self, action, when):
		if self.crash_on == when and self.crash_arg in (None, action.arguments['n']):
			await asyncio.Event().wait()

	async def run(self, action):
		self.on_run(action)
		if action.arguments['n'] == 'refused':
			raise NotDone('The ledger said no.')
		await self._stop(action, 'before')
		self.path.write_text(json.dumps([*self.effects, action.id]))
		await self._stop(action, 'after')
		if action.arguments['n'] == 'explodes':
			raise RuntimeError('lost the answer')
		return 'Written.'

	async def lookup(self, action):
		return action.id in self.effects

	async def current(self, action):
		return self.source

	def operation(self, **changed):
		return replace(Operation(run=self.run, refusal=lambda: self.refusal, lookup=self.lookup), **changed)


@pytest.fixture
def ledger(tmp_path):
	return Ledger(tmp_path / 'ledger.json')


@pytest.fixture
def path(tmp_path):
	return str(tmp_path / 'bt.db')


@pytest.fixture
def store(path):
	db = TranscriptStore(path)
	yield db
	db.close()


def _propose(store, *names, source=None):
	"""One pitch with an action per name. 'group:name' puts it in a group."""
	made = []
	for name in names:
		group, _, n = name.rpartition(':')
		made.append(Proposal('ledger', {'n': n}, f'Write {n}', group, source))
	pitch = actions.propose(store, 'bt', 'Ledger', 'Want me to write these?', made)
	return pitch, [p.id for p in made]


def _states(store, ids):
	return [actions.get(store, i).state for i in ids]


def _pairs(store, ids):
	return [{'action_id': i, 'revision': actions.get(store, i).revision} for i in ids]


def _decide(store, decision, ids, request='r1', pairs=None):
	args = {'decision': decision, 'actions': pairs or _pairs(store, ids)}
	return Commands(store).run(MAC, request, 'decide', args)


def _runner(store, operation):
	return ActionRunner(lambda: store, lambda kind: operation if kind == 'ledger' else None)


def _run(store, operation):
	async def go():
		runner = _runner(store, operation)
		runner.recover()
		runner.kick()
		await runner.idle()
	asyncio.run(go())


def _crash(store, operation, ids):
	"""Runs until the operation hangs in the middle of a call, then kills the process there."""
	async def go():
		runner = _runner(store, operation)
		runner.kick()
		for _ in range(500):
			await asyncio.sleep(0.001)
			if 'running' in _states(store, ids):
				break
		await asyncio.sleep(0.02)  # let the effect happen
		await runner.stop()
	asyncio.run(go())


def _entries(store, kind, after=None):
	with store.transaction() as conn:
		page = changes.page(conn, *(after or ('', 0)))
	return [e for e in page.entries if e['kind'] == kind], (page.epoch, page.seq)


# -- pitches --


def test_a_pitch_joins_the_chat_list_when_the_owner_replies(store):
	pitch, _ = _propose(store, 'a')
	assert [(t.role, t.text) for t in store.history(pitch)] == [('bt', 'Want me to write these?')]
	assert store.list_sessions() == []
	ticket = DirectTurns(store).begin(pitch, 'reply', 1, 'claude', 'Why?', MAC)
	assert [h['role'] for h in ticket.history] == ['bt', 'user']
	assert [(s['id'], s['label']) for s in store.list_sessions()] == [(pitch, 'Ledger')]


def test_ordinary_conversations_stay_in_the_list_before_their_first_message(store):
	sid = store.new_session()
	assert [s['id'] for s in store.list_sessions()] == [sid]


def test_the_feed_shares_pitches_and_actions_without_arguments(store):
	pitch, [a, b] = _propose(store, 'Pause:a', 'b')
	[shared], _ = _entries(store, 'pitch')
	assert shared['id'] == pitch and shared['revision'] == 1
	assert {k: shared['state'][k] for k in ('title', 'text', 'provider')} == {
		'title': 'Ledger', 'text': 'Want me to write these?', 'provider': 'bt'}
	seen, cursor = _entries(store, 'action')
	assert [(e['id'], e['revision'], e['state']['group'], e['state']['position']) for e in seen] == [
		(a, 1, 'Pause', 0), (b, 1, '', 1)]
	assert all('arguments' not in e['state'] for e in seen)
	_decide(store, 'decline', [a])
	[moved], _ = _entries(store, 'action', cursor)
	assert (moved['id'], moved['revision'], moved['state']['state']) == (a, 2, 'declined')


def test_opening_catches_up_with_writes_the_feed_missed(path):
	store = TranscriptStore(path)
	pitch, [a] = _propose(store, 'a')
	_, cursor = _entries(store, 'action')
	store._conn.execute("UPDATE actions SET state = 'declined', revision = 2")
	store._conn.execute("UPDATE pitches SET revision = 2")
	store._conn.commit()
	store.close()
	store = TranscriptStore(path)
	assert [(e['id'], e['revision']) for e in _entries(store, 'action', cursor)[0]] == [(a, 2)]
	assert [(e['id'], e['revision']) for e in _entries(store, 'pitch', cursor)[0]] == [(pitch, 2)]
	store.close()


# -- decisions --


def test_a_decision_names_only_what_it_covers(store, ledger):
	_, ids = _propose(store, 'Pause:a', 'Pause:b', 'Promote:c')
	receipt = _decide(store, 'approve', ids[:2])
	assert receipt.result == {'actions': [{'action_id': i, 'revision': 2, 'state': 'approved'} for i in ids[:2]]}
	_decide(store, 'decline', ids[2:], 'r2')
	_run(store, ledger.operation())
	assert _states(store, ids) == ['succeeded', 'succeeded', 'declined']
	assert ledger.effects == ids[:2]


def test_one_stale_pair_refuses_the_whole_decision_and_names_it(store):
	_, ids = _propose(store, 'a', 'b', 'c')
	seen = _pairs(store, ids)
	_decide(store, 'decline', ids[1:2])
	with pytest.raises(StaleActions) as caught:
		_decide(store, 'approve', ids, 'r2', pairs=seen)
	assert caught.value.code == 'conflict'
	assert caught.value.stale == [{'action_id': ids[1], 'revision': 2}]
	assert 'Write b' in str(caught.value) and 'Write a' not in str(caught.value)
	assert _states(store, ids) == ['proposed', 'declined', 'proposed']
	with pytest.raises(DirectError):
		Commands(store).receipt(MAC, 'r2')


@pytest.mark.parametrize('state', ['approved', 'running', 'uncertain', 'succeeded', 'declined', 'superseded', 'cancelled'])
def test_only_waiting_or_failed_actions_can_be_approved(store, state):
	_, [a] = _propose(store, 'a')
	with store.transaction() as conn:
		conn.execute('UPDATE actions SET state = ?', (state,))
	with pytest.raises(StaleActions):
		_decide(store, 'approve', [a])
	assert _states(store, [a]) == [state]


def test_an_unknown_action_and_a_repeated_one_are_refused(store):
	_, [a] = _propose(store, 'a')
	with pytest.raises(DirectError) as caught:
		_decide(store, 'approve', [], pairs=[*_pairs(store, [a]), {'action_id': 'gone', 'revision': 1}])
	assert caught.value.code == 'not_found'
	with pytest.raises(ValueError):
		_decide(store, 'approve', [], pairs=_pairs(store, [a, a]))
	with pytest.raises(ValueError):
		Commands(store).run(MAC, 'r3', 'decide', {'decision': 'approve', 'actions': []})
	assert _states(store, [a]) == ['proposed']


def test_a_decision_commits_with_its_receipt_or_not_at_all(store):
	_, ids = _propose(store, 'a', 'b')
	store._conn.execute("CREATE TRIGGER stop BEFORE INSERT ON command_receipts BEGIN SELECT RAISE(ABORT, 'disk'); END")
	with pytest.raises(sqlite3.Error):
		_decide(store, 'approve', ids)
	assert _states(store, ids) == ['proposed', 'proposed']


def test_a_repeated_decision_returns_its_receipt_and_runs_nothing_again(store, ledger):
	_, ids = _propose(store, 'a')
	pairs = _pairs(store, ids)
	first = _decide(store, 'approve', ids, pairs=pairs)
	_run(store, ledger.operation())
	assert _decide(store, 'approve', ids, pairs=pairs) == first
	_run(store, ledger.operation())
	assert ledger.effects == ids and _states(store, ids) == ['succeeded']


# -- running --


def test_running_is_saved_before_the_call_and_the_outcome_after(store, ledger):
	_, ids = _propose(store, 'a')
	during = []
	ledger.on_run = lambda action: during.append((action.id, *_states(store, ids)))
	_decide(store, 'approve', ids)
	_run(store, ledger.operation())
	assert during == [(ids[0], 'running')]
	done = actions.get(store, ids[0])
	assert (done.state, done.outcome, done.revision) == ('succeeded', 'Written.', 4)


def test_each_action_keeps_its_own_outcome(store, ledger):
	_, ids = _propose(store, 'a', 'refused', 'b')
	_decide(store, 'approve', ids)
	_run(store, ledger.operation())
	assert _states(store, ids) == ['succeeded', 'failed', 'succeeded']
	assert actions.get(store, ids[1]).outcome == 'The ledger said no.'


def test_a_failed_action_runs_again_only_after_a_new_decision(store, ledger):
	_, [a] = _propose(store, 'refused')
	calls = []
	ledger.on_run = lambda action: calls.append(action.id)
	_decide(store, 'approve', [a])
	_run(store, ledger.operation())
	_run(store, ledger.operation())
	assert calls == [a]
	_decide(store, 'approve', [a], 'r2')
	assert actions.get(store, a).outcome is None
	_run(store, ledger.operation())
	assert calls == [a, a]


def test_a_revoked_grant_stops_an_approved_action(store, ledger):
	_, [a] = _propose(store, 'a')
	_decide(store, 'approve', [a])
	ledger.refusal = 'The ledger is turned off.'
	_run(store, ledger.operation())
	stopped = actions.get(store, a)
	assert (stopped.state, stopped.outcome) == ('cancelled', 'The ledger is turned off.')
	assert ledger.effects == []


def test_an_operation_this_server_does_not_have_is_cancelled(store):
	_, [a] = _propose(store, 'a')
	_decide(store, 'approve', [a])
	_run(store, None)
	assert _states(store, [a]) == ['cancelled']


def test_a_changed_source_needs_a_new_approval(store, ledger):
	pitch, [a] = _propose(store, 'Pause:a', source='v1')
	_decide(store, 'approve', [a])
	ledger.source = 'v2'
	operation = ledger.operation(source=ledger.current)
	_run(store, operation)
	_run(store, operation)
	assert ledger.effects == [] and _states(store, [a]) == ['superseded']
	[again] = [e['state'] for e in _entries(store, 'action')[0] if e['state']['state'] == 'proposed']
	assert (again['pitch_id'], again['group'], again['summary']) == (pitch, 'Pause', 'Write a') and again['id'] != a
	_decide(store, 'approve', [again['id']], 'r2')
	_run(store, operation)
	assert ledger.effects == [again['id']]


def test_an_action_whose_source_cannot_be_read_waits(store, ledger):
	_, [a] = _propose(store, 'a', source='v1')
	_, [b] = _propose(store, 'b')
	_decide(store, 'approve', [a, b])

	async def unreadable(action):
		raise OSError('offline')

	_run(store, ledger.operation(source=unreadable))
	assert _states(store, [a, b]) == ['approved', 'succeeded']
	ledger.source = 'v1'
	_run(store, ledger.operation(source=ledger.current))
	assert ledger.effects == [b, a]


# -- crashes --


def test_a_crash_after_the_effect_is_reconciled_without_a_second_one(path, ledger):
	store = TranscriptStore(path)
	_, [a] = _propose(store, 'a')
	_decide(store, 'approve', [a])
	ledger.crash_on = 'after'
	_crash(store, ledger.operation(), [a])
	assert _states(store, [a]) == ['running'] and ledger.effects == [a]
	store.close()

	ledger.crash_on = None
	store = TranscriptStore(path)
	_run(store, ledger.operation())
	assert _states(store, [a]) == ['succeeded'] and ledger.effects == [a]
	store.close()


def test_a_crash_before_the_effect_fails_and_is_not_retried(store, ledger):
	_, [a] = _propose(store, 'a')
	_decide(store, 'approve', [a])
	ledger.crash_on = 'before'
	_crash(store, ledger.operation(), [a])
	ledger.crash_on = None
	_run(store, ledger.operation())
	assert _states(store, [a]) == ['failed'] and ledger.effects == []


def _cannot_say(answer):
	async def lookup(action):
		if answer is None:
			return None
		raise answer
	return lookup


@pytest.mark.parametrize('lookup', [None, _cannot_say(None), _cannot_say(OSError('offline'))])
def test_an_effect_nobody_can_confirm_stays_uncertain(store, ledger, lookup):
	_, [a] = _propose(store, 'a')
	_decide(store, 'approve', [a])
	ledger.crash_on = 'after'
	_crash(store, ledger.operation(), [a])
	ledger.crash_on = None
	for _ in range(2):
		_run(store, ledger.operation(lookup=lookup))
	assert _states(store, [a]) == ['uncertain'] and ledger.effects == [a]
	assert actions.get(store, a).outcome
	# The destination can be asked later.
	_run(store, ledger.operation())
	assert _states(store, [a]) == ['succeeded'] and ledger.effects == [a]


def test_a_lost_answer_is_checked_without_a_restart(store, ledger):
	_, [a] = _propose(store, 'explodes')
	_decide(store, 'approve', [a])
	_run(store, ledger.operation())
	assert _states(store, [a]) == ['succeeded'] and ledger.effects == [a]


def test_a_call_that_never_returns_becomes_uncertain(store, ledger, monkeypatch):
	monkeypatch.setattr('bt.action_runner.CALL_SECONDS', 0.02)
	_, ids = _propose(store, 'a', 'b')
	_decide(store, 'approve', ids)
	ledger.crash_on, ledger.crash_arg = 'after', 'a'
	_run(store, ledger.operation(lookup=None))
	assert _states(store, ids) == ['uncertain', 'succeeded']


def test_a_partly_applied_batch_finishes_after_a_restart(path, ledger):
	store = TranscriptStore(path)
	_, ids = _propose(store, 'a', 'b', 'c')
	_decide(store, 'approve', ids)
	ledger.crash_on, ledger.crash_arg = 'after', 'b'
	_crash(store, ledger.operation(), ids[1:2])
	assert _states(store, ids) == ['succeeded', 'running', 'approved'] and ledger.effects == ids[:2]
	store.close()

	ledger.crash_on = None
	store = TranscriptStore(path)
	_run(store, ledger.operation())
	assert _states(store, ids) == ['succeeded'] * 3 and ledger.effects == ids
	store.close()


# -- agent calls --


@pytest.fixture
def agents(monkeypatch):
	monkeypatch.setattr(config, '_config', replace(config.get_config(), mcp_token='a' * 40))


def _memory(name, body='B.'):
	return {'name': name, 'description': 'D.', 'body': body}


def _restarted(store):
	"""A new process on this database, left until it has nothing to do."""
	async def go():
		queue = Approvals(store)
		queue.start()
		await queue.actions.idle()
		await queue.stop()
	asyncio.run(go())


def test_an_accepted_agent_call_survives_a_crash(path, agents):
	store = TranscriptStore(path)

	async def accept_then_die():
		queue = Approvals(store)
		queue.actions.kick = lambda: None  # the process ends right after the decision is saved
		row = await queue.queue('mcp', 'memory_write', 's', _memory('crash-fact'))
		assert queue.answer(row.id, 'accept', None)

	asyncio.run(accept_then_die())
	assert get_memory().read('crash-fact') is None
	store.close()
	store = TranscriptStore(path)
	_restarted(store)
	assert get_memory().read('crash-fact').body == 'B.'
	store.close()


def test_an_agent_call_is_a_pitch_of_one_action(store):
	row = asyncio.run(Approvals(store).queue('mcp', 'memory_write', 'memory_write name=x', _memory('x')))
	[pitch], _ = _entries(store, 'pitch')
	[action], _ = _entries(store, 'action')
	assert action['id'] == row.id and action['state']['pitch_id'] == pitch['id']
	assert 'memory_write name=x' in pitch['state']['text']  # all the model sees when the owner asks about it
	assert pitch['state']['provider'] == 'mcp' and action['state']['summary'] == 'memory_write name=x'
	assert store.list_sessions() == [] and store.pending_requests() == []


def test_turning_agents_off_stops_a_call_they_had_queued(store):
	async def go():
		queue = Approvals(store)
		row = await queue.queue('mcp', 'memory_write', 's', _memory('revoked-fact'))
		queue.answer(row.id, 'accept', None)
		await queue.actions.idle()
		return row.id
	action = asyncio.run(go())  # no agent token is set
	assert _states(store, [action]) == ['cancelled'] and get_memory().read('revoked-fact') is None


def test_a_memory_changed_since_the_call_asks_again(store, agents):
	get_memory().write('shared-fact', 'D.', 'old')

	async def go():
		queue = Approvals(store)
		seen = []
		queue.listen(lambda event, row: seen.append((event, row.id)))
		row = await queue.queue('mcp', 'memory_write', 's', _memory('shared-fact', 'agent'))
		get_memory().write('shared-fact', 'D.', 'the owner corrected this')
		queue.start()
		queue.answer(row.id, 'accept', None)
		await queue.actions.idle()
		await asyncio.sleep(0)
		[again] = queue.pending()
		await queue.stop()
		assert again.id != row.id
		assert seen == [('request', row.id), ('resolved', row.id), ('request', again.id)]
	asyncio.run(go())
	assert get_memory().read('shared-fact').body == 'the owner corrected this'


@pytest.mark.parametrize('found, state', [('wanted', 'succeeded'), ('before', 'failed'), ('other', 'uncertain')])
def test_a_memory_write_cut_off_is_settled_by_reading_it_back(store, agents, found, state):
	get_memory().write('cut-fact', 'D.', 'before')

	async def queued():
		return (await Approvals(store).queue('mcp', 'memory_write', 's', _memory('cut-fact', 'wanted'))).id
	action = asyncio.run(queued())
	_decide(store, 'approve', [action])
	with store.transaction() as conn:
		actions.move(conn, action, 'running')
	get_memory().write('cut-fact', 'D.', found)
	_restarted(store)
	assert _states(store, [action]) == [state] and get_memory().read('cut-fact').body == found


def _allowed(store, arguments):
	async def go():
		queue = Approvals(store)
		row = await queue.queue('mcp', 'memory_write', 's', arguments)
		queue.answer(row.id, 'accept', None)
		await queue.actions.idle()
		return row.id
	return asyncio.run(go())


@pytest.mark.parametrize('bad', [{'name': '!!!'}, {'name': 5}, {'description': 5}, {'body': 5}, {'body': ''}, {'type': 'nope'}])
def test_a_call_with_bad_arguments_fails(store, agents, bad):
	assert _states(store, [_allowed(store, {**_memory('bad-args'), **bad})]) == ['failed']


def test_a_write_that_landed_before_its_error_is_done(store, agents):
	get_memory().write('good', 'D.', 'B.')
	broken = get_memory()._path('broken')
	broken.write_bytes(b'\xff')  # rebuilding the index after the write fails on this
	try:
		action = _allowed(store, _memory('landed'))
	finally:
		broken.unlink()
	assert _states(store, [action]) == ['succeeded'] and get_memory().read('landed').body == 'B.'


@pytest.mark.parametrize('body', ['a\r\nb', 'a\rb', 'a\nb'])
def test_a_written_memory_has_its_expected_revision_whatever_its_line_endings(body):
	get_memory().write('endings', 'D.', body)
	assert get_memory().revision('endings') == get_memory().expected_revision('endings', 'D.', body)


def test_a_check_that_failed_is_made_again(store, ledger):
	_, [action] = _propose(store, 'explodes')
	_decide(store, 'approve', [action])
	trouble = [OSError('the drive is away')]

	async def lookup(asked):
		if trouble:
			raise trouble.pop()
		return await ledger.lookup(asked)

	async def go():
		runner = _runner(store, ledger.operation(lookup=lookup))
		runner.kick()
		await runner.idle()
		assert _states(store, [action]) == ['uncertain']
		runner.kick()
		await runner.idle()
	asyncio.run(go())
	assert _states(store, [action]) == ['succeeded'] and ledger.effects == [action]


def test_an_old_queued_call_does_not_replace_a_later_correction(store, agents):
	get_memory().write('adopted-fact', 'D.', 'old')
	store.add_request(RequestRow('old', None, 'mcp', 'memory_write', 's', 'pending', None, 5.0, json.dumps(_memory('adopted-fact'))))
	_restarted(store)
	get_memory().write('adopted-fact', 'D.', 'corrected')

	async def go():
		queue = Approvals(store)
		queue.answer('old', 'accept', None)
		await queue.actions.idle()
	asyncio.run(go())
	assert _states(store, ['old']) == ['superseded'] and get_memory().read('adopted-fact').body == 'corrected'


def test_requests_queued_by_an_older_server_become_pitches(path, agents):
	store = TranscriptStore(path)
	store.add_request(RequestRow('old', None, 'mcp', 'memory_write', 'the call', 'pending', None, 5.0, json.dumps(_memory('old-fact'))))
	store.add_request(RequestRow('live', None, 'claude', 'Bash', 'ls', 'pending', None, 6.0))
	cursor = _entries(store, 'request')[1]
	store.close()
	store = TranscriptStore(path)
	_restarted(store)
	queue = Approvals(store)
	assert [(r.id, r.summary, r.created_at) for r in queue.pending()] == [('old', 'the call', 5.0)]
	settled = {e['id']: (e['revision'], e['state']['status']) for e in _entries(store, 'request', cursor)[0]}
	assert settled == {'old': (2, 'moved'), 'live': (2, 'expired')}
	_restarted(store)
	assert len(_entries(store, 'pitch')[0]) == 1

	async def go():
		queue.answer('old', 'accept', None)
		await queue.actions.idle()
	asyncio.run(go())
	assert get_memory().read('old-fact') is not None
	store.close()


# -- over the sockets --


@pytest.fixture
def client(monkeypatch, agents):
	db = TranscriptStore(':memory:')
	monkeypatch.setattr(gateway, 'store', db)
	monkeypatch.setattr(chat_ws, 'store', db)
	monkeypatch.setattr('bt.transcript.store._STORE', db)
	with TestClient(gateway.app, base_url='https://testserver') as c:
		yield c


INBOX = json.loads((Path(__file__).parent / 'fixtures/direct/inbox.json').read_text())


def test_the_app_decides_and_every_client_hears(client):
	store = gateway.store
	row = client.portal.call(approvals.APPROVALS.queue, 'mcp', 'memory_write', 'memory_write name=wire-fact', _memory('wire-fact'))
	pitch = actions.get(store, row.id).pitch_id
	turn = store.history('inbox')[-1].id

	def shared(frame):
		"""The frame with this run's ids and times replaced by the fixture's."""
		text = json.dumps(frame).replace(row.id, 'action-1').replace(pitch, 'pitch-1').replace(turn, 'turn-1')
		value = json.loads(text)
		for entry in value.get('entries', []):
			for key in ('created_at', 'updated_at'):
				if key in (entry['state'] or {}):
					entry['state'][key] = 1000.0
		return value

	with client.websocket_connect('/chat/ws') as web, client.websocket_connect('/runtime/v1/ws') as mac:
		web.receive_json()
		mac.send_json({'v': 2, 'type': 'hello', 'profile_id': MAC})
		mac.receive_json()
		mac.send_json({'v': 2, 'type': 'sync', 'epoch': '', 'after': 0})
		page = shared(mac.receive_json())
		assert [e for e in page['entries'] if e['kind'] in ('pitch', 'action')] == INBOX['entries']

		def ask(name):
			mac.send_json(json.loads(json.dumps(INBOX[name]['send']).replace('action-1', row.id)))
			while (frame := mac.receive_json())['type'] == 'changes':
				pass
			return shared(frame)

		assert ask('stale') == INBOX['stale']['receive']
		assert ask('decide') == INBOX['decide']['receive']
		while (frame := web.receive_json())['type'] != 'request_resolved':
			pass
		assert (frame['id'], frame['decision']) == (row.id, 'accept')
		client.portal.call(approvals.APPROVALS.actions.idle)
		again = ask('decide')
		assert again == INBOX['decide']['receive']
	assert _states(store, [row.id]) == ['succeeded'] and get_memory().read('wire-fact') is not None
	assert client.get('/requests').json() == []
	assert client.post(f'/requests/{row.id}', json={'decision': 'accept'}).status_code == 409
