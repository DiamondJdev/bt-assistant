"""Texting BT in Inbox: what one message starts, what BT is given, and what it may decide. Fake providers."""

import asyncio
import time
from dataclasses import replace
from datetime import datetime

import pytest

from bt import config, job_runner
from bt.library import get_memory
from bt.llm.handoff import HEADER_FIRST
from bt.llm.provider import TextDelta, TurnEnd
from bt.tools import registry
from bt.tools.registry import ToolFailure, ToolSpec
from bt.transcript import actions, inbox, jobs
from bt.transcript.actions import Proposal
from bt.transcript.direct import DirectError
from bt.transcript.inbox import INBOX
from fakes.codex_replay import FAKE_CODEX, sent, use_fixture
from fakes.job_rig import Rig, calls, fails, hangs, reply, script, sync
from test_actions import Ledger
from test_jobs import _last_process, steps

STANDING = 'inbox-instructions'


@pytest.fixture(autouse=True)
def ledger_tool(monkeypatch):
	async def never(ctx, **args):
		raise AssertionError('a reply ran this without asking')
	registry.load_builtins()
	monkeypatch.setitem(registry._REGISTRY, 'ledger', ToolSpec('ledger', 'Write.', {'n': {'type': 'string'}}, ('n',), never, None, 5.0, needs_approval=True))
	yield
	for left in get_memory()._files():
		left.unlink()


@pytest.fixture
def path(tmp_path):
	return str(tmp_path / 'bt.db')


@pytest.fixture
def ledger(tmp_path):
	return Ledger(tmp_path / 'ledger.json')


class InboxRig(Rig):
	"""`typed` is whether typing is enough to approve a ledger change."""

	def __init__(self, path, ledger, typed=True, **options):
		super().__init__(path, ledger, operation=ledger.operation(typed_yes=typed), **options)
		self.approvals.actions._find = self.approvals.actions._find_for_job

	def last(self):
		turns = self.store.history(INBOX) if self.has_inbox() else []
		return turns[-1].id if turns else None

	def has_inbox(self):
		with self.store.transaction() as conn:
			return conn.execute('SELECT 1 FROM sessions WHERE id = ?', (INBOX,)).fetchone() is not None

	def send(self, text, quoted=None, seen='newest', request=None):
		seen = self.last() if seen == 'newest' else seen
		return self.command('inbox_send', {'text': text, 'quoted_turn_id': quoted, 'seen_turn_id': seen}, request)

	def ask(self, *names, text='Write these?'):
		"""Something else BT asks the owner. Returns the actions' ids."""
		made = [Proposal('ledger', {'n': n}, f'Write {n}') for n in names]
		actions.propose(self.store, 'bt', 'Ledger', text, made)
		return [each.id for each in made]

	def state(self, action_id):
		return actions.get(self.store, action_id).state

	def pitches(self):
		with self.store.transaction() as conn:
			return [tuple(each) for each in conn.execute('SELECT id, turn_id, revision FROM pitches')]

	def talk(self):
		return [(t.role, t.text) for t in self.store.history(INBOX)]

	def turn(self, key='claude'):
		return self.providers[key].turns[-1]


def answers(rig, request, answer='yes', then='Okay.'):
	return calls(rig, ('decide_request', {'request': request[:8], 'answer': answer}), then=then)


# -- sending --


@sync
async def test_a_message_gets_a_reply(path, ledger):
	async with InboxRig(path, ledger, claude=[reply('At 2:00 PM.')]) as rig:
		sent = rig.send('When are office hours?')
		await rig.reaches(sent['job_id'], 'completed')
		turns = rig.store.history(INBOX)
		assert [(t.role, t.text, t.input_mode, t.compute) for t in turns] == [
			('user', 'When are office hours?', 'text', None), ('bt', 'At 2:00 PM.', None, 'claude')]
		assert (sent['turn_id'], sent['revision']) == (turns[0].id, 1)
		assert rig.job(sent['job_id'])['result_turn_id'] == turns[1].id and rig.job(sent['job_id'])['kind'] == 'reply'
		[conv] = rig.providers['claude'].conversations
		assert conv.model == 'opus' and 'Write like a text message' in conv.instructions
		assert rig.providers['claude'].opened == [None] and rig.providers['claude'].sessions[0].closed
		assert rig.store.list_sessions() == []


@sync
async def test_the_same_send_twice_is_one_message(path, ledger):
	async with InboxRig(path, ledger, claude=[reply('Hi.')]) as rig:
		first = rig.send('Hello', request='r1', seen=None)
		await rig.reaches(first['job_id'], 'completed')
		assert rig.send('Hello', request='r1', seen=None) == first
		await rig.quiet()
		assert rig.talk() == [('user', 'Hello'), ('bt', 'Hi.')]


@pytest.mark.parametrize('change', [{'quoted': 'gone'}, {'seen': 'gone'}, {'text': ' '}, {'text': 'x' * 16_001}, {'quoted': 'chat'}])
def test_a_send_that_cannot_be_right_saves_nothing(path, ledger, change):
	rig = InboxRig(path, ledger)
	sid = rig.chat('Hi')
	change = {name: rig.store.history(sid)[0].id if value == 'chat' else value for name, value in change.items()}
	with pytest.raises((DirectError, ValueError)) as caught:
		rig.send(**{'text': 'Hello', **change})
	assert 'text' in change or caught.value.code == 'not_found'
	assert not rig.has_inbox() and jobs.open_ids(rig.store) == []
	rig.store.close()


def test_quick_messages_get_one_reply(path, ledger):
	@sync
	async def go():
		rig = InboxRig(path, ledger, claude=[reply('All three.')])
		sent = [rig.send(text) for text in ('one', 'two', 'three')]  # BT hasn't started yet
		async with rig:
			assert len({each['job_id'] for each in sent}) == 1
			await rig.reaches(sent[0]['job_id'], 'completed')
			assert rig.talk() == [('user', 'one'), ('user', 'two'), ('user', 'three'), ('bt', 'All three.')]
			assert all(text in rig.turn().text for text in ('one', 'two', 'three')) and rig.turn().preamble is None
	go()


@sync
async def test_a_message_while_bt_replies_gets_its_own_and_knows_the_first(path, ledger):
	async with InboxRig(path, ledger) as rig:
		gate = asyncio.Event()

		async def slow(turn, io):
			await gate.wait()
			yield TextDelta('m', 0, 'United 1473.')
			yield TurnEnd('completed')
		script(rig, slow, reply('1 hour 50 minutes.'))
		first = rig.send('Which flight?')
		await rig.until(lambda: rig.providers['claude'].turns)
		second = rig.send('How long is the layover?')
		assert second['job_id'] != first['job_id']
		await asyncio.sleep(0.03)
		assert len(rig.providers['claude'].turns) == 1  # one at a time
		gate.set()
		await rig.reaches(second['job_id'], 'completed')
		assert [text for role, text in rig.talk() if role == 'bt'] == ['United 1473.', '1 hour 50 minutes.']
		assert 'Which flight?' in rig.turn().preamble and 'United 1473.' in rig.turn().preamble
		assert 'layover' in rig.turn().text and 'layover' not in rig.turn().preamble and 'flight' not in rig.turn().text


@sync
async def test_a_long_job_does_not_hold_up_a_reply(path, ledger):
	async with InboxRig(path, ledger, claude=[hangs, reply('Hi.')]) as rig:
		long = rig.delegate(rig.chat('Research'))
		await rig.until(lambda: rig.providers['claude'].turns)
		await rig.until(lambda: rig.job(rig.send('Hello', request='r', seen=None)['job_id'])['state'] == 'completed')
		assert rig.job(long)['state'] == 'running' and rig.talk()[-1] == ('bt', 'Hi.')


def test_a_restart_during_a_reply_answers_once(path, ledger):
	async def dies(rig):
		rig.__class__ = InboxRig
		rig.approvals.start()
		rig.runner.start()
		sent = rig.send('Hello', seen=None)
		await rig.until(lambda: rig.providers['claude'].turns)
		assert rig.send('Still there?')['job_id'] != sent['job_id']  # it has started, so this one waits
		return sent['job_id']
	job = _last_process(path, ledger, dies, claude=[hangs])

	@sync
	async def restarted():
		async with InboxRig(path, ledger, claude=[reply('First.'), reply('Second.')]) as rig:
			await rig.until(lambda: len(rig.talk()) == 4)
			assert rig.job(job)['state'] == 'completed'
			assert rig.talk()[2:] == [('bt', 'First.'), ('bt', 'Second.')]
	restarted()


@sync
async def test_stopping_a_reply_says_so(path, ledger):
	async with InboxRig(path, ledger, claude=[hangs]) as rig:
		sent = rig.send('Hello')
		await rig.until(lambda: rig.providers['claude'].turns)
		rig.cancel(sent['job_id'])
		await rig.reaches(sent['job_id'], 'cancelled')
		assert rig.talk()[-1] == ('bt', 'Stopped.')


# -- providers --


@sync
async def test_the_other_provider_answers_when_one_fails(path, ledger):
	async with InboxRig(path, ledger, claude=[fails('usage_limit')], codex=[reply('From Codex.')]) as rig:
		await rig.reaches(rig.send('Hello')['job_id'], 'completed')
		assert rig.store.history(INBOX)[-1].compute == 'codex' and rig.providers['codex'].conversations[0].model is None


@sync
async def test_with_no_provider_a_message_waits_and_later_ones_join_it(path, ledger, monkeypatch):
	monkeypatch.setattr(job_runner, 'RETRY_SECS', 0.05)
	async with InboxRig(path, ledger, claude=[reply('Back.')], ready=()) as rig:
		job = rig.send('Hello')['job_id']
		await rig.until(lambda: rig.job(job)['state'] == 'paused')
		assert rig.send('Anyone?')['job_id'] == job
		rig.ready = {'claude'}
		await rig.until(lambda: rig.job(job)['state'] == 'completed')
		await rig.quiet()
		assert rig.talk() == [('user', 'Hello'), ('user', 'Anyone?'), ('bt', 'Back.')]
		assert 'Hello' in rig.turn().text and 'Anyone?' in rig.turn().text


@sync
async def test_a_reply_that_fails_says_why_and_the_next_one_works(path, ledger):
	async with InboxRig(path, ledger, claude=[fails('other', 'Too odd.'), reply('Hi.')], codex=[fails('other')]) as rig:
		await rig.reaches(rig.send('Hello')['job_id'], 'failed')
		assert rig.talk()[-1] == ('bt', "I couldn't answer that. Too odd.")
		await rig.reaches(rig.send('Again')['job_id'], 'completed')


@sync
async def test_bts_own_trouble_ends_a_reply_instead_of_blocking_inbox(path, ledger):
	async with InboxRig(path, ledger, claude=[reply('Hi.')]) as rig:
		working, rig.runner._run = rig.runner._run, lambda job, key: 1 / 0
		await rig.reaches(rig.send('Hello')['job_id'], 'failed')
		assert rig.talk()[-1][1].startswith("I couldn't answer that.")
		rig.runner._run = working
		await rig.reaches(rig.send('Again')['job_id'], 'completed')


# -- what BT is given --


@sync
async def test_bt_gets_dated_history_the_quote_and_the_open_requests(path, ledger):
	get_memory().write(STANDING, 'What Pilot wants.', 'Never mention the gym.', 'feedback')
	async with InboxRig(path, ledger, claude=[reply('Sure.')]) as rig:
		[old, new] = [rig.ask('a', text='Move the dentist?')[0], rig.ask('b', text='Move the lab block?')[0]]
		asked = rig.store.history(INBOX)[0]
		rig.decide('decline', rig.ask('c')[0])
		await rig.reaches(rig.send('Can we do Tuesday instead?', quoted=asked.id)['job_id'], 'completed')
		turn, when = rig.turn(), f'{datetime.fromtimestamp(asked.ts):%b %-d, %-I:%M %p}'
		assert turn.preamble.startswith(HEADER_FIRST) and f'BT: ({when}) Move the dentist?' in turn.preamble
		assert 'about BT\'s “Write these?”' in turn.preamble  # the "No" says what it answered
		assert 'Move the dentist?' in turn.text and turn.text.endswith('Can we do Tuesday instead?')
		assert f'[{old[:8]}] Write a' in turn.note and f'[{new[:8]}] Write b' in turn.note and 'Write c' not in turn.note
		assert 'Never mention the gym.' in turn.note


@sync
async def test_a_second_try_does_not_see_messages_that_wait_for_their_own_reply(path, ledger):
	async with InboxRig(path, ledger) as rig:
		failing = asyncio.Event()

		async def breaks(turn, io):
			await failing.wait()
			for event in fails('crashed'):
				yield event
		script(rig, breaks, reply('1 hour 50 minutes.'))
		script(rig, calls(rig, ('search_inbox', {'words': 'layover'}), ('bt_conversation_read', {'at': 1, 'count': 9}), key='codex', then='United 1473.'), key='codex')
		with rig.store.transaction() as conn:
			inbox.post(conn, 'Morning.')
		rig.send('Which flight?')
		await rig.until(lambda: rig.providers['claude'].turns)
		second = rig.send('How long is the layover?')['job_id']
		with rig.store.transaction() as conn:
			inbox.post(conn, 'Your bag is checked.')
		failing.set()
		await rig.reaches(second, 'completed')
		retried = rig.turn('codex')
		assert 'layover' not in retried.preamble + retried.text and 'Your bag is checked.' in retried.preamble
		assert rig.said[0] == 'Nothing found.' and 'Morning.' in rig.said[1] and 'layover' not in rig.said[1]
		assert 'layover' in rig.turn().text and 'United 1473.' in rig.turn().preamble



@sync
async def test_old_messages_are_left_out_and_can_be_found(path, ledger):
	async with InboxRig(path, ledger) as rig:
		with rig.store.transaction() as conn:
			inbox.post(conn, 'The brake pads have 3,000 miles left.', ts=time.time() - 9_000_000)
			for n in range(400):
				inbox.post(conn, f'Note {n}: ' + 'x' * 80)
		script(rig, calls(rig, ('search_inbox', {'words': 'when are my brakes due'}), ('bt_conversation_read', {'at': 1, 'count': 1})))
		job = rig.send('When are my brakes due?')['job_id']
		await rig.reaches(job, 'completed')
		assert len(rig.turn().preamble.encode()) <= 8_000 and 'Note 399' in rig.turn().preamble and 'brake' not in rig.turn().preamble
		assert rig.said[0].startswith('[message 1, ') and '3,000 miles' in rig.said[0]
		assert 'When are my brakes due' not in rig.said[0] and '3,000 miles' in rig.said[1]
		assert steps(rig, job) == [('tool', 'search_inbox', True), ('tool', 'bt_conversation_read', True)]


# -- deciding by typing --


@sync
async def test_yes_approves_the_newest_request_and_no_other(path, ledger):
	async with InboxRig(path, ledger) as rig:
		[old], [new] = rig.ask('a'), rig.ask('b')
		script(rig, answers(rig, new))
		job = rig.send('yes')['job_id']
		await rig.reaches(job, 'completed')
		await rig.until(lambda: rig.state(new) == 'succeeded')
		assert rig.state(old) == 'proposed' and ledger.effects == [new]
		assert [text for role, text in rig.talk() if role == 'user'] == ['yes']  # no pressed "Yes" beside it
		assert 'Done. Written.' in [text for _, text in rig.talk()]
		assert steps(rig, job) == [('tool', 'decide_request', True)]


@sync
async def test_no_declines(path, ledger):
	async with InboxRig(path, ledger, typed=False) as rig:
		[one] = rig.ask('a')
		script(rig, answers(rig, one, 'no'))
		await rig.reaches(rig.send('nah')['job_id'], 'completed')
		assert rig.state(one) == 'declined' and ledger.effects == []


@sync
async def test_a_request_the_owner_had_not_seen_cannot_be_decided(path, ledger):
	async with InboxRig(path, ledger) as rig:
		[seen] = rig.ask('a')
		at = rig.last()
		[unseen] = rig.ask('b')
		script(rig, calls(rig, *[('decide_request', {'request': each[:8], 'answer': 'yes'}) for each in (unseen, 'nonsense', seen)]))
		job = rig.send('yes', seen=at)['job_id']
		await rig.reaches(job, 'completed')
		assert rig.state(unseen) == 'proposed' and [isinstance(each, ToolFailure) for each in rig.said] == [True, True, False]
		await rig.until(lambda: rig.state(seen) == 'succeeded')
		assert [worked for _, _, worked in steps(rig, job)] == [False, False, True]
		script(rig, answers(rig, unseen))
		await rig.reaches(rig.send('yes', seen=None)['job_id'], 'completed')
		assert rig.state(unseen) == 'proposed'  # an app that showed nothing


def test_joined_messages_decide_only_what_the_first_had_seen(path, ledger):
	@sync
	async def go():
		rig = InboxRig(path, ledger)
		rig.ask('a')
		rig.send('hello')
		[newer] = rig.ask('b')
		rig.send('yes')
		script(rig, answers(rig, newer))
		async with rig:
			await rig.until(lambda: rig.talk()[-1] == ('bt', 'Okay.'))
			assert rig.state(newer) == 'proposed'
	go()


@sync
async def test_an_old_yes_does_not_approve_what_replaced_its_request(path, ledger):
	async with InboxRig(path, ledger) as rig:
		[one] = rig.ask('a')
		rig.store._conn.execute("UPDATE actions SET source_revision = 'v1'")
		ledger.source = 'v2'
		changed = rig.approvals.actions._find_for_job('ledger')
		rig.approvals.actions._find = lambda kind: replace(changed, source=ledger.current)

		async def late(turn, io):  # the button is pressed while BT reads the typed yes
			rig.decide('approve', one)
			await rig.until(lambda: rig.state(one) == 'superseded')
			[again] = rig.actions('proposed')
			for each in (one, again.id):
				rig.said.append(await rig.tools()['decide_request'].run({'request': each[:8], 'answer': 'yes'}))
			yield TextDelta('m', 0, 'It changed.')
			yield TurnEnd('completed')
		rig.said = []
		script(rig, late)
		await rig.reaches(rig.send('yes')['job_id'], 'completed')
		[again] = rig.actions('proposed')
		assert all(isinstance(each, ToolFailure) for each in rig.said) and ledger.effects == []
		# Inbox said that it asks again, so a yes after that counts.
		script(rig, answers(rig, again.id))
		await rig.reaches(rig.send('yes')['job_id'], 'completed')
		await rig.until(lambda: rig.state(again.id) != 'proposed')


@sync
async def test_a_yes_sent_before_a_reply_asked_cannot_approve_what_it_asks(path, ledger):
	"""BT makes the request while it writes, and something else is posted before the reply shows it."""
	async with InboxRig(path, ledger) as rig:
		asked, finish = asyncio.Event(), asyncio.Event()

		async def asks_slowly(turn, io):
			await rig.tools()['ledger'].run({'n': 'hidden'})
			asked.set()
			await finish.wait()
			yield TextDelta('m', 0, 'Want me to write it?')
			yield TurnEnd('completed')

		async def says_yes(turn, io):
			[hidden] = rig.actions('proposed')
			rig.said = [turn.note, await rig.tools()['decide_request'].run({'request': hidden.id[:8], 'answer': 'yes'})]
			yield TextDelta('m', 0, 'Okay.')
			yield TurnEnd('completed')
		script(rig, asks_slowly, says_yes)
		rig.send('Write it')
		await asked.wait()
		with rig.store.transaction() as conn:
			inbox.post(conn, 'Your flight is on time.')
		job = rig.send('yes')['job_id']
		finish.set()
		await rig.reaches(job, 'completed')
		assert "Pilot hadn't seen it" in rig.said[0] and isinstance(rig.said[1], ToolFailure)
		assert [each.state for each in rig.actions()] == ['proposed']
		script(rig, answers(rig, rig.actions()[0].id))
		await rig.reaches(rig.send('yes')['job_id'], 'completed')
		await rig.until(lambda: rig.actions('succeeded'))



@sync
async def test_what_cannot_be_undone_needs_the_button(path, ledger):
	async with InboxRig(path, ledger, typed=False) as rig:
		[one] = rig.ask('a')
		script(rig, answers(rig, one))
		await rig.reaches(rig.send('yes')['job_id'], 'completed')
		assert rig.state(one) == 'proposed' and 'press Yes' in rig.said[0]


def test_only_what_can_be_undone_takes_a_typed_yes():
	from bt.action_runner import tool_operation
	assert {kind: tool_operation(kind).typed_yes for kind in ('memory_write', 'install_skill', 'save_schedule', 'delete_skill')} == {
		'memory_write': True, 'install_skill': True, 'save_schedule': True, 'delete_skill': False}


def test_a_crash_after_a_decision_never_decides_again(path, ledger):
	async def dies(rig):
		rig.__class__ = InboxRig
		rig.approvals.actions._find = rig.approvals.actions._find_for_job
		[older], [newer] = rig.ask('a'), rig.ask('b')

		async def decides_then_hangs(turn, io):
			await rig.tools()['decide_request'].run({'request': newer[:8], 'answer': 'yes'})
			await asyncio.Event().wait()
			yield
		script(rig, decides_then_hangs)
		rig.approvals.start()
		rig.runner.start()
		rig.send('yes')
		await rig.until(lambda: rig.state(newer) == 'succeeded')
		return older, newer
	older, newer = _last_process(path, ledger, dies, operation=ledger.operation(typed_yes=True))

	@sync
	async def restarted():
		async with InboxRig(path, ledger, claude=[reply('Approved.'), reply('Yes?')]) as rig:
			await rig.until(lambda: rig.talk()[-1] == ('bt', 'Approved.'))
			assert 'decide_request' not in rig.tools() and 'search_inbox' in rig.tools()
			assert 'yes to “Write b”' in rig.turn().note
			assert rig.state(older) == 'proposed' and ledger.effects == [newer]
			job = [each for each in rig.store._conn.execute("SELECT id FROM jobs")][0][0]
			assert steps(rig, job) == [('tool', 'decide_request', True)]
			await rig.reaches(rig.send('and the other?')['job_id'], 'completed')
			assert 'decide_request' in rig.tools()  # a new message may decide again
	restarted()


@sync
async def test_the_other_provider_does_not_decide_again_either(path, ledger):
	async with InboxRig(path, ledger, codex=[reply('Approved.')]) as rig:
		[one] = rig.ask('a')

		async def decides_then_breaks(turn, io):
			await rig.tools()['decide_request'].run({'request': one[:8], 'answer': 'yes'})
			for event in fails('crashed'):
				yield event
		script(rig, decides_then_breaks)
		await rig.reaches(rig.send('yes')['job_id'], 'completed')
		assert 'decide_request' not in rig.tools('codex') and rig.talk()[-1] == ('bt', 'Approved.')


@sync
async def test_a_message_after_a_decision_gets_its_own_reply_after_that_one(path, ledger, monkeypatch):
	monkeypatch.setattr(job_runner, 'RETRY_SECS', 0.2)
	async with InboxRig(path, ledger, ready=('claude',)) as rig:
		[one] = rig.ask('a')

		async def decides_then_runs_out(turn, io):
			await rig.tools()['decide_request'].run({'request': one[:8], 'answer': 'no'})
			for event in fails('usage_limit'):
				yield event
		script(rig, decides_then_runs_out, reply('Declined.'), reply('Morning.'))
		first = rig.send('no')['job_id']
		await rig.reaches(first, 'paused')
		second = rig.send('good morning')['job_id']
		assert second != first
		await rig.reaches(second, 'completed')
		assert [turn.text.split('\n')[-1] for turn in rig.providers['claude'].turns] == ['no', 'no', 'good morning']
		assert [text for role, text in rig.talk() if role == 'bt'][1:] == ['Declined.', 'Morning.']


# -- asking --


@sync
async def test_a_reply_that_asks_ends_at_once_and_carries_the_request(path, ledger):
	async with InboxRig(path, ledger) as rig:
		script(rig, calls(rig, ('ledger', {'n': 'a'}), then='Want me to write a?'))
		job = rig.send('Write a')['job_id']
		await rig.reaches(job, 'completed')
		[asked] = rig.actions('proposed')
		assert 'starts you again' not in rig.said[0]
		assert rig.talk()[1:] == [('bt', 'Want me to write a?')]  # not also as a message of its own
		assert rig.pitches() == [(asked.pitch_id, rig.last(), 2)]
		assert steps(rig, job) == []  # asking isn't doing, and the request is under the message
		rig.decide('approve', asked.id)
		await rig.until(lambda: rig.state(asked.id) == 'succeeded')
		await rig.quiet()
		assert rig.talk()[2:] == [('user', 'Yes'), ('bt', 'Done. Written.')]
		assert len(rig.providers['claude'].turns) == 1  # an outcome doesn't start the model


@sync
async def test_a_reply_that_fails_after_it_asked_still_carries_the_request(path, ledger):
	async with InboxRig(path, ledger, ready=('claude',)) as rig:
		async def asks_then_fails(turn, io):
			await rig.tools()['ledger'].run({'n': 'a'})
			for event in fails('other', 'Too odd.'):
				yield event
		script(rig, asks_then_fails)
		await rig.reaches(rig.send('Write a')['job_id'], 'failed')
		assert [turn for _, turn, _ in rig.pitches()] == [rig.last()]
		assert len(rig.providers['claude'].turns) == 1


@sync
async def test_a_skill_drafted_in_a_reply_is_under_that_reply(path, ledger, monkeypatch):
	async with InboxRig(path, ledger) as rig:
		monkeypatch.setattr('bt.skill_drafts.get_store', lambda: rig.store)
		script(rig, calls(rig, ('draft_skill', {'name': 'lab-report', 'description': 'Lab reports.', 'body': 'Write it.'}), then='Drafted it.'))
		await rig.reaches(rig.send('Draft a lab skill')['job_id'], 'completed')
		assert [text for role, text in rig.talk() if role == 'bt'] == ['Drafted it.']
		assert [turn for _, turn, _ in rig.pitches()] == [rig.last()]


@sync
async def test_two_requests_under_one_reply_are_told_apart(path, ledger):
	async with InboxRig(path, ledger) as rig:
		script(rig, calls(rig, ('ledger', {'n': 'a'}), ('ledger', {'n': 'b'}), then='Both?'))
		await rig.reaches(rig.send('Write a and b')['job_id'], 'completed')
		first, second = sorted(rig.actions('proposed'), key=lambda each: each.summary)
		rig.decide('approve', first.id)
		await rig.until(lambda: len(rig.talk()) == 4)
		assert rig.talk()[2:] == [('user', f'Yes to: {first.summary}'), ('bt', f'Done: {first.summary}. Written.')]
		assert rig.state(second.id) == 'proposed'



# -- standing instructions --


@sync
async def test_standing_instructions_change_without_asking(path, ledger):
	async with InboxRig(path, ledger) as rig:
		script(rig, calls(rig, ('set_standing_instructions', {'text': 'Never mention the gym.'})), calls(rig, ('set_standing_instructions', {'text': ''})))
		await rig.reaches(rig.send('Stop asking about the gym')['job_id'], 'completed')
		assert get_memory().find(STANDING).body == 'Never mention the gym.' and rig.actions() == []
		await rig.reaches(rig.send('Forget that')['job_id'], 'completed')
		assert 'Never mention the gym.' in rig.turn().note and get_memory().find(STANDING) is None


@pytest.mark.parametrize('text', ['Never mention work.', ''])
@sync
async def test_standing_instructions_that_cannot_be_read_are_never_replaced(path, ledger, text):
	get_memory().write(STANDING, 'What Pilot wants.', 'Never mention the gym.', 'feedback')
	[file] = [each for each in get_memory()._files() if each.stem == STANDING]
	file.write_text('Never mention the gym.')  # edited by hand, without its description
	async with InboxRig(path, ledger) as rig:
		script(rig, calls(rig, ('set_standing_instructions', {'text': text})))
		await rig.reaches(rig.send('No work either')['job_id'], 'completed')
		assert "can't be read" in rig.turn().note and isinstance(rig.said[0], ToolFailure)
		assert file.read_text() == 'Never mention the gym.'



# -- on Codex --


def test_codex_gets_inboxs_prompt_and_tools(path, ledger, monkeypatch, tmp_path):
	log = use_fixture(monkeypatch, tmp_path, 'text')
	monkeypatch.setattr(config, '_config', replace(
		config.get_config(), provider='codex', codex_bin=FAKE_CODEX, codex_home=str(tmp_path / 'home'), codex_cwd=str(tmp_path / 'cwd'),
	))

	@sync
	async def go():
		async with InboxRig(path, ledger, ready=('codex',)) as rig:
			rig.runner._provider = job_runner.own_provider
			await rig.reaches(rig.send('Hello')['job_id'], 'completed')
	go()
	[start] = [frame['params'] for frame in sent(log, 'thread/start')]
	assert start['ephemeral'] and 'Write like a text message' in start['baseInstructions'] and 'model' not in start
	assert start['config']['mcp_servers']['bt']['url'] == config.get_config().mcp_url
