"""Every conversation keeps track of the actions made from it, whichever version or copy is asked about."""

import asyncio

import pytest

from bt.companion import direct as companion
from bt.llm.provider import TurnInput
from bt.llm.handoff import actions_note
from bt.llm.provider import TurnInput
from bt.llm.turns import prepare_turn
from bt.transcript import actions
from bt.transcript.actions import Proposal
from bt.transcript.commands import Commands
from bt.transcript.direct import DirectTurns, Fork
from bt.transcript.store import TranscriptStore

MAC = 'mac-dev'


@pytest.fixture
def store(tmp_path):
	db = TranscriptStore(str(tmp_path / 'bt.db'))
	yield db
	db.close()


def _pitch(store, *names):
	return actions.propose(store, 'bt', 'Gym', 'Want me to?', [Proposal('ledger', {'n': n}, f'Write {n}', id=n) for n in names])


def _reply(direct, sid, revision, request, text='Hi', fork=None):
	ticket = direct.begin(sid, request, revision, 'claude', text, MAC, fork=fork)
	direct.finish(ticket.turn_id, ticket.revision, 'completed', 'Sure.', None)
	return ticket


def _set(store, action_id, *states):
	with store.transaction() as conn:
		for state in states:
			actions.move(conn, action_id, state)


def test_a_new_version_is_told_what_was_already_done(store):
	direct, sid = DirectTurns(store), _pitch(store, 'a', 'b')
	first = _reply(direct, sid, 1, 'r1')
	_set(store, 'a', 'approved', 'running', 'succeeded')
	again = direct.begin(sid, 'r2', 1, 'claude', 'Hi', MAC, fork=Fork(store.history(sid)[0].id))
	assert again.branch_id != first.branch_id
	assert [(a['kind'], a['summary'], a['state'], a['branch_id']) for a in again.actions] == [
		('ledger', 'Write a', 'succeeded', 'main'), ('ledger', 'Write b', 'proposed', 'main')]
	assert direct.status(MAC, session_id=sid).actions == again.actions


def test_other_conversations_actions_are_left_out(store):
	_pitch(store, 'a')
	assert DirectTurns(store).begin('', 'r1', 0, 'claude', 'Hi', MAC).actions == ()


def test_a_copy_keeps_the_links_and_later_actions_stay_apart(store):
	direct, sid = DirectTurns(store), _pitch(store, 'a')
	_reply(direct, sid, 1, 'r1')

	def copy(source, request):
		args = {'session_id': source, 'branch_id': 'main', 'turn_id': store.history(source)[-1].id}
		return Commands(store).run(MAC, request, 'fork_conversation', args).result['session_id']

	target = copy(sid, 'c1')
	assert [a['summary'] for a in store.linked_actions(target)] == ['Write a']
	_set(store, 'a', 'approved', 'running', 'succeeded')
	assert [a['state'] for a in store.linked_actions(target)] == ['succeeded']  # it did happen
	with store.transaction() as conn:
		actions.insert_action(conn, sid, 1, Proposal('ledger', {}, 'Later'), 5.0)
	assert [a['summary'] for a in store.linked_actions(target)] == ['Write a']
	assert [a['summary'] for a in store.linked_actions(copy(target, 'c2'))] == ['Write a']


def test_a_model_on_firefly_gets_the_outcomes_too(store):
	sid = _pitch(store, 'a')
	_set(store, 'a', 'approved', 'running', 'succeeded')
	turn = asyncio.run(prepare_turn(sid, 'Again?', None, store=store))
	assert 'succeeded: Write a' in turn.note
	assert 'Actions' not in asyncio.run(prepare_turn(store.new_session(), 'Hi', None, store=store)).note


def test_the_note_says_nothing_when_there_is_nothing():
	assert actions_note([]) == ''
	assert 'failed: Write a (It was full.)' in actions_note([{'state': 'failed', 'summary': 'Write a', 'outcome': 'It was full.'}])


def test_outcomes_take_room_before_history(store):
	some = [{'state': 'succeeded', 'summary': 'x' * 300, 'outcome': None}]
	with_them = companion._budget({}, TurnInput('Hi', actions_note(some), []), ())
	assert with_them.needed - companion._budget({}, TurnInput('Hi', '', []), ()).needed >= 100


def _start(**extra):
	return {'provider': 'claude', 'session_id': 's', 'history': [{'role': 'user', 'text': 'Hi'}], 'revision': 1, 'seen_revision': 0, **extra}


def test_the_macs_runtime_takes_them_from_the_ticket():
	assert companion._parse(_start()).actions == ''
	made = companion._parse(_start(actions=[{'state': 'succeeded', 'summary': 'Write a', 'outcome': None, 'kind': 'x', 'branch_id': 'main'}]))
	assert 'succeeded: Write a' in made.actions
	for bad in ('x', [1], [{'state': 'succeeded'}]):
		with pytest.raises(ValueError):
			companion._parse(_start(actions=bad))
