"""The Inbox conversation: its messages, its search, the requests they carry, and what it refuses."""

import asyncio
import sqlite3
import time
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from bt.action_runner import ActionRunner
from bt.approvals import Approvals
from bt.gateway import chat_ws, gateway
from bt.titler import Titler
from bt.transcript import actions, changes, inbox
from bt.transcript.actions import Proposal
from bt.transcript.commands import Commands
from bt.transcript.direct import DirectError, DirectTurns
from bt.transcript.inbox import INBOX
from bt.transcript.store import TranscriptStore
from test_actions import Ledger

MAC = 'mac-dev'


@pytest.fixture
def path(tmp_path):
	return str(tmp_path / 'bt.db')


@pytest.fixture
def store(path):
	db = TranscriptStore(path)
	yield db
	db.close()


@pytest.fixture
def ledger(tmp_path):
	return Ledger(tmp_path / 'ledger.json')


def post(store, text, **fields):
	with store.transaction() as conn:
		return inbox.post(conn, text, **fields)


def propose(store, *names, text='Want me to write these?'):
	made = [Proposal('ledger', {'n': n}, f'Write {n}') for n in names]
	return actions.propose(store, 'bt', 'Ledger', text, made), [each.id for each in made]


def pitch(store, pitch_id):
	with store.transaction() as conn:
		return changes.LOADERS['pitch'](conn, pitch_id)


def press(store, verdict, *ids, request=None):
	pairs = [{'action_id': each, 'revision': actions.get(store, each).revision} for each in ids]
	request = request or f'{verdict}-{"-".join(ids)}-{time.time()}'
	return Commands(store).run(MAC, request, 'decide', {'decision': verdict, 'actions': pairs})


def said(store):
	return [(turn.role, turn.text) for turn in store.history(INBOX)]


def run_approved(store, operation):
	async def go():
		runner = ActionRunner(lambda: store, lambda kind: operation)
		runner.recover()
		runner.kick()
		await runner.idle()
	asyncio.run(asyncio.wait_for(go(), 10))


def feed(store):
	with store.transaction() as conn:
		return {(each['kind'], each['id']): each for each in changes.page(conn, '', 0).entries}


# -- messages --


def test_a_message_is_saved_shared_and_found(store):
	first = post(store, 'The mechanic says the front brake pads have 3,000 miles left.')
	post(store, 'Noted.', role='user', quoted_turn_id=first)
	turns = store.shown_history(INBOX)
	assert [(t.role, t.quoted_turn_id) for t in turns] == [('bt', None), ('user', first)]
	assert feed(store)['branch', f'{INBOX}/main']['revision'] == 2
	with store.transaction() as conn:
		assert [hit['text'] for hit in inbox.search(conn, 'when do the brakes need changing?')] == [turns[0].text]


def test_a_found_question_comes_with_its_place_and_its_answer(store):
	post(store, 'Morning.')
	post(store, 'The kitchen sink is leaking', role='user', ts=1_000.0)
	post(store, 'Call Odell Plumbing.', ts=1_001.0)
	with store.transaction() as conn:
		[hit] = inbox.search(conn, 'sinks')
	assert hit == {'at': 1, 'ts': 1_000.0, 'role': 'user', 'text': 'The kitchen sink is leaking', 'answer': 'Call Odell Plumbing.'}


@pytest.mark.parametrize('words', ['', 'a of', '"', 'NEAR(', 'text:x" OR *', "'; --"])
def test_odd_words_to_look_for_find_nothing_and_break_nothing(store, words):
	post(store, 'Hello there.')
	with store.transaction() as conn:
		assert inbox.search(conn, words) == []


@pytest.mark.parametrize('words', ['PR', '14', 'the PR'])
def test_short_words_are_found(store, words):
	post(store, 'Hello.')
	post(store, 'The PR is due on the 14th, in room 14.')
	with store.transaction() as conn:
		assert len(inbox.search(conn, words)) == 1



def test_search_gives_the_best_eight_and_leaves_out_what_is_being_answered(store):
	made = [post(store, f'gym note {n}') for n in range(10)]
	with store.transaction() as conn:
		assert len(inbox.search(conn, 'gym')) == 8
		assert [hit['text'] for hit in inbox.search(conn, 'gym', leave_out=made[1:])] == ['gym note 0']


# -- what Inbox refuses --


COMMANDS = {
	'rename_conversation': {'session_id': INBOX, 'title': 'Mine'},
	'delete_conversation': {'session_id': INBOX},
	'fork_conversation': {'session_id': INBOX, 'branch_id': 'main', 'turn_id': None},
	'delegate': {'session_id': INBOX, 'branch_id': 'main', 'turn_id': None, 'instruction': 'Go', 'provider': 'claude'},
}


@pytest.mark.parametrize('name', COMMANDS)
def test_inbox_cannot_be_used_as_a_chat_by_a_command(store, name):
	turn = post(store, 'Hello.')
	args = COMMANDS[name] | ({'turn_id': turn} if 'turn_id' in COMMANDS[name] else {})
	with pytest.raises(DirectError) as caught:
		Commands(store).run(MAC, 'r', name, args)
	assert caught.value.code == 'invalid'
	assert said(store) == [('bt', 'Hello.')]
	# The same command on a chat works.
	sid = store.new_session()
	turn = store.add_turn(sid, 'user', 'Hi').id
	Commands(store).run(MAC, 's', name, args | {'session_id': sid} | ({'turn_id': turn} if 'turn_id' in args else {}))


@pytest.mark.parametrize('exists', [True, False])
def test_a_mac_turn_cannot_start_in_inbox(store, exists):
	if exists:
		post(store, 'Hello.')
	with pytest.raises(DirectError) as caught:
		DirectTurns(store).begin(INBOX, 'r', 1 if exists else 0, 'claude', 'Hi', MAC)
	assert caught.value.code == 'invalid'


def test_web_chat_and_voice_do_not_find_inbox(store, monkeypatch):
	post(store, 'Hello.')
	with pytest.raises(KeyError), store.conversation(INBOX):  # the lease voice takes too
		pass
	monkeypatch.setattr(gateway, 'store', store)
	monkeypatch.setattr(chat_ws, 'store', store)
	client = TestClient(gateway.app)
	assert client.post('/chat', json={'text': 'Hi', 'session_id': INBOX}).status_code == 404
	assert client.get('/history', params={'session_id': INBOX}).json()[0]['text'] == 'Hello.'  # reading it works


def test_inbox_is_not_in_the_chat_list_or_its_search(store):
	post(store, 'Marmalade.', role='user')
	sid = store.new_session()
	store.add_turn(sid, 'user', 'Marmalade too')
	assert [each['id'] for each in store.list_sessions()] == [sid]
	assert [each['id'] for each in store.list_sessions('marmalade')] == [sid]


def test_inbox_never_gets_a_title(store):
	asked = []

	async def go():
		titler = Titler(lambda: store)
		titler._name = lambda session_id: asked.append(session_id) or asyncio.sleep(0)
		titler.start()
		post(store, 'Hello.')
		sid = store.new_session()
		store.add_turn(sid, 'bt', 'Hi')
		await asyncio.sleep(0.05)
		await titler.stop()
		return sid
	assert asyncio.run(go()) == asked[0] and len(asked) == 1


# -- requests are messages --


def test_a_request_is_a_message_in_inbox_and_keeps_its_own_conversation(store):
	made, _ = propose(store, 'a', text='Want me to write a?')
	assert said(store) == [('bt', 'Want me to write a?')]
	shown = pitch(store, made)
	assert shown['turn_id'] == store.history(INBOX)[0].id and shown['text'] == 'Want me to write a?'
	assert [turn.text for turn in store.history(made)] == ['Want me to write a?']  # what "Ask questions" opens
	with pytest.raises(sqlite3.Error):  # both or neither
		store._conn.execute("CREATE TEMP TRIGGER stop BEFORE INSERT ON actions BEGIN SELECT RAISE(ABORT, 'disk'); END")
		propose(store, 'b')
	assert len(said(store)) == 1


def test_an_outside_agents_call_is_a_message_too(store):
	actions.propose_call(store, 'mcp', Proposal('ledger', {'n': 'a'}, 'Write a'))
	assert said(store) == [('bt', 'An agent asks to run ledger: Write a')]


# -- what the owner pressed --


def test_pressing_yes_or_no_is_the_owners_answer(store):
	made, ids = propose(store, 'a', 'b', 'c')
	asked = pitch(store, made)['turn_id']
	press(store, 'approve', *ids[:2], request='r1')
	press(store, 'decline', ids[2])
	assert [(t.text, t.input_mode, t.quoted_turn_id) for t in store.history(INBOX)[1:]] == [
		('Yes to: Write a, Write b', 'button', asked), ('No to: Write c', 'button', asked)]
	other, [one] = propose(store, 'd')
	press(store, 'approve', one)
	assert (store.history(INBOX)[-1].text, store.history(INBOX)[-1].quoted_turn_id) == ('Yes', pitch(store, other)['turn_id'])


def test_a_repeated_or_refused_press_says_nothing_more(store):
	_, [one] = propose(store, 'a')
	pair = {'decision': 'approve', 'actions': [{'action_id': one, 'revision': 1}]}
	Commands(store).run(MAC, 'r1', 'decide', pair)
	Commands(store).run(MAC, 'r1', 'decide', pair)
	with pytest.raises(DirectError):
		Commands(store).run(MAC, 'r2', 'decide', pair)
	assert [text for _, text in said(store)[1:]] == ['Yes']


def test_an_answer_from_web_chat_is_kept_too(store, ledger):
	async def go():
		approvals = Approvals(store, lambda kind: ledger.operation())
		asked = await approvals.queue('mcp', 'ledger', 'Write a', {'n': 'a'})
		assert approvals.answer(asked.id, 'decline', None)
		await approvals.stop()
	asyncio.run(go())
	assert said(store)[1:] == [('user', 'No')]


# -- what became of them --


def test_a_batch_is_reported_once_when_the_last_one_ends(store, ledger):
	made, ids = propose(store, 'a', 'refused', 'c')
	press(store, 'approve', *ids)
	before = []
	ledger.on_run = lambda action: before.append(len(said(store)))
	run_approved(store, ledger.operation())
	assert before == [2, 2, 2]
	last = store.history(INBOX)[-1]
	assert len(said(store)) == 3 and last.quoted_turn_id == pitch(store, made)['turn_id']
	assert last.text.splitlines() == ['Done: Write a. Written.', "That didn't work: Write refused. The ledger said no.", 'Done: Write c. Written.']
	# A second try reports only itself.
	ledger.run, original = (lambda action: original(replace(action, arguments={'n': 'ok'}))), ledger.run
	press(store, 'approve', ids[1])
	run_approved(store, ledger.operation())
	assert store.history(INBOX)[-1].text == 'Done: Write refused. Written.'


def test_what_was_declined_is_not_reported(store, ledger):
	_, ids = propose(store, 'a', 'b')
	press(store, 'decline', ids[1])
	press(store, 'approve', ids[0])
	run_approved(store, ledger.operation())
	assert said(store)[-1] == ('bt', 'Done: Write a. Written.')


def test_a_changed_source_is_reported_as_a_new_question(store, ledger):
	_, [one] = propose(store, 'a')
	store._conn.execute("UPDATE actions SET source_revision = 'v1'")
	press(store, 'approve', one)
	ledger.source = 'v2'
	run_approved(store, ledger.operation(source=ledger.current))
	[again] = actions.in_state(store, 'proposed')
	last = store.history(INBOX)[-1]
	assert last.text == f'Not done yet. {actions.CHANGED}' and last.ts >= again.created_at


def test_a_cancelled_and_an_uncertain_change_say_so(store, ledger):
	_, [one] = propose(store, 'a')
	press(store, 'approve', one)
	ledger.refusal = 'The ledger is off.'
	run_approved(store, ledger.operation())
	assert said(store)[-1] == ('bt', 'Not done. The ledger is off.')
	_, [two] = propose(store, 'explodes')
	ledger.refusal = None
	press(store, 'approve', two)
	run_approved(store, ledger.operation(lookup=None))
	assert said(store)[-1][1].startswith("I can't tell whether this happened. BT lost track")


# -- databases from before --


def _forget_inbox(path):
	"""The same database as an older server left it."""
	conn = sqlite3.connect(path)
	conn.executescript("""
		DROP TABLE inbox_search;
		ALTER TABLE turns DROP COLUMN quoted_turn_id;
		ALTER TABLE pitches DROP COLUMN turn_id;
		ALTER TABLE pitches DROP COLUMN reported;
		ALTER TABLE jobs DROP COLUMN kind;
		ALTER TABLE jobs DROP COLUMN decides_upto;
		DELETE FROM changes WHERE object_id = 'inbox/main';
		DELETE FROM turns WHERE session_id = 'inbox';
		DELETE FROM sessions WHERE id = 'inbox';
	""")
	conn.close()


def test_older_pitches_become_messages_once(path, ledger):
	store = TranscriptStore(path)
	first, [done] = propose(store, 'a', text='First?')
	second, _ = propose(store, 'b', text='Second?')
	with store.transaction() as conn:
		actions.decide(conn, 'approve', [(done, 1)])
	run_approved(store, ledger.operation())
	made = [pitch(store, each)['created_at'] for each in (first, second)]
	store.close()
	_forget_inbox(path)
	for _ in range(2):
		store = TranscriptStore(path)
		turns = store.history(INBOX)
		assert [(t.text, t.ts) for t in turns] == [('First?', made[0]), ('Second?', made[1])]
		assert [pitch(store, each)['turn_id'] for each in (first, second)] == [t.id for t in turns]
		entries = feed(store)
		assert entries['pitch', first]['revision'] == 2 and entries['branch', f'{INBOX}/main']['revision'] == 2
		store.close()


def test_what_an_older_server_already_finished_is_not_reported_again(path, ledger):
	store = TranscriptStore(path)
	_, ids = propose(store, 'a', 'b')
	with store.transaction() as conn:
		actions.decide(conn, 'approve', [(ids[0], 1)])
	run_approved(store, ledger.operation())
	store.close()
	_forget_inbox(path)
	store = TranscriptStore(path)
	press(store, 'approve', ids[1])
	run_approved(store, ledger.operation())
	assert said(store)[-1] == ('bt', 'Done: Write b. Written.')
	store.close()


def test_messages_written_without_the_index_are_found_after_opening(path):
	"""Another version of the server may have made the conversation and the kind column first."""
	store = TranscriptStore(path)
	post(store, 'Indexed gym note.')
	store._conn.execute("INSERT INTO turns (id, session_id, ts, role, text) VALUES ('t', 'inbox', 2, 'bt', 'Brake pads.')")
	store._conn.execute("DROP TABLE inbox_search")
	store._conn.execute('ALTER TABLE jobs DROP COLUMN decides_upto')  # kind stays
	store._conn.commit()
	store.close()
	for _ in range(2):
		store = TranscriptStore(path)
		with store.transaction() as conn:
			assert [hit['text'] for hit in inbox.search(conn, 'brake gym note')] == ['Indexed gym note.', 'Brake pads.']
			assert conn.execute('SELECT COUNT(*) FROM inbox_search').fetchone() == (2,)
		store.close()
