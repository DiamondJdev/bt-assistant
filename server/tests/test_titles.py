"""Chat titles: one run for each new chat, and the owner's names, which always win."""

import asyncio
import uuid
from contextlib import asynccontextmanager
from dataclasses import replace

import pytest
from pydantic import ValidationError

from bt import config, job_runner, titler
from bt.llm.claude import ask_owner, claude_options
from bt.llm.claude_tools import bt_mcp_server
from bt.llm.provider import TextDelta, TurnEnd, TurnIO
from bt.titler import Titler
from bt.transcript import changes, jobs
from bt.transcript.commands import Commands
from bt.transcript.direct import DirectError, DirectTurns
from bt.transcript.store import TranscriptStore, Turn
from fakes.codex_replay import FAKE_CODEX, sent, use_fixture
from fakes.job_rig import MAC, fails, reply, sync
from fakes.provider import FakeProvider


class Chats:
	"""BT's database with a titler on it. Each provider answers every run with the same script."""

	def __init__(self, path, answer=None):
		self.store = TranscriptStore(path)
		self.providers = {key: FakeProvider([answer or reply('Named by BT')] * 9, key) for key in ('claude', 'codex')}
		self.titler = Titler(lambda: self.store, self.provider)

	@asynccontextmanager
	async def provider(self, key):
		yield self.providers[key]

	async def __aenter__(self):
		await asyncio.sleep(0.01)  # chats made before this are older than the titler
		self.titler.start()
		return self

	async def __aexit__(self, *_):
		await self.titler.stop()
		self.store.close()

	def begin(self, sid, text, provider='claude'):
		at = self.store.turn_count(sid) if sid else 0
		return DirectTurns(self.store).begin(sid, str(uuid.uuid4()), at, provider, text, MAC)

	async def end(self, ticket, status='completed'):
		said = 'An answer.' if status == 'completed' else ''
		DirectTurns(self.store).finish(ticket.turn_id, ticket.revision, status, said, None)
		await self.quiet()

	async def say(self, sid, text, status='completed', provider='claude'):
		ticket = self.begin(sid, text, provider)
		await self.end(ticket, status)
		return ticket.session_id

	async def quiet(self):
		await asyncio.sleep(0.02)

	def rename(self, sid, title, request=None):
		return Commands(self.store).run(MAC, request or str(uuid.uuid4()), 'rename_conversation', {'session_id': sid, 'title': title}).result

	def label(self, sid):
		return next(s['label'] for s in self.store.list_sessions() if s['id'] == sid)

	@property
	def runs(self):
		return sum(len(p.turns) for p in self.providers.values())


@pytest.fixture
def path(tmp_path):
	return str(tmp_path / 'bt.db')


def feed(store):
	with store.transaction() as conn:
		return [e for e in changes.page(conn, '', 0, limit=1000).entries if e['kind'] == 'chat']


# -- one run for each new chat --


@sync
async def test_a_new_chat_is_named_once_after_its_first_reply(path):
	async with Chats(path) as chats:
		sid = await chats.say('', 'How do B-trees split?')
		assert chats.label(sid) == 'Named by BT'
		for _ in range(5):
			await chats.say(sid, 'And then?')
		assert chats.runs == 1
		[entry] = feed(chats.store)
		assert (entry['id'], entry['state']) == (sid, {'title': 'Named by BT'})
		[turn] = chats.providers['claude'].turns
		assert 'How do B-trees split?' in turn.text and 'An answer.' in turn.text


@sync
async def test_replies_from_the_server_and_from_jobs_name_a_chat_too(path):
	async with Chats(path) as chats:
		sid = chats.store.new_session()
		chats.store.add_turn(sid, 'user', 'Hi')
		chats.store.add_turn(sid, 'bt', 'Hello.', compute='codex')
		with chats.store.transaction() as conn:
			job = jobs.delegate(conn, '', 'main', '', 'Research it', 'claude', None)
			jobs.cancel(conn, job['job_id'], 1)
		jobs.deliver(chats.store, job['job_id'])
		await chats.quiet()
		assert {chats.label(sid), chats.label(job['session_id'])} == {'Named by BT'}
		assert len(chats.providers['codex'].turns) == 1  # the one that wrote the reply


@sync
async def test_a_failed_first_turn_waits_for_a_reply(path):
	async with Chats(path) as chats:
		sid = await chats.say('', 'Hi', 'failed')
		assert (chats.label(sid), chats.runs) == ('Hi', 0)
		await chats.say(sid, 'Again')
		assert (chats.label(sid), chats.runs) == ('Named by BT', 1)


@sync
async def test_a_reply_on_another_version_of_the_chat_names_it(path):
	async with Chats(path) as chats:
		first = chats.begin('', 'Asked first')
		DirectTurns(chats.store).finish(first.turn_id, first.revision, 'failed', '', None)
		sid = first.session_id
		with chats.store.transaction() as conn:
			conn.execute("INSERT INTO branches (session_id, branch_id, created_at) VALUES (?, 'other', 1)", (sid,))
			conn.execute("UPDATE sessions SET active_branch = 'other' WHERE id = ?", (sid,))
		with chats.store.transaction():
			chats.store.insert_turn(Turn('late', sid, 9e9, 'bt', 'Its answer.', compute='claude'))
		await chats.quiet()
		assert chats.label(sid) == 'Named by BT'
		[turn] = chats.providers['claude'].turns
		assert 'Asked first' in turn.text and 'Its answer.' in turn.text


async def _never_ends(turn, io):
	await asyncio.sleep(60)
	yield TurnEnd('completed')


@sync
async def test_a_run_that_fails_is_not_repeated(path, monkeypatch):
	monkeypatch.setattr(titler, 'RUN_SECS', 0.01)
	for answer in (fails('usage_limit'), _never_ends, reply(' \n" "')):
		async with Chats(path, answer) as chats:
			sid = await chats.say('', 'Hi')
			for _ in range(3):
				await chats.say(sid, 'More')
			assert (chats.label(sid), chats.runs) == ('Hi', 1)
			assert all(s.closed for s in chats.providers['claude'].sessions)


@sync
async def test_an_older_chat_is_never_named(path):
	before = Chats(path)
	talked = before.begin('', 'talked')
	DirectTurns(before.store).finish(talked.turn_id, 1, 'completed', 'An answer.', None)
	silent = before.begin('', 'silent')
	DirectTurns(before.store).finish(silent.turn_id, 1, 'failed', '', None)
	waiting = before.begin('', 'waiting')
	before.store.close()
	async with Chats(path) as chats:
		await chats.end(waiting)
		for ticket in (talked, silent, waiting):
			await chats.say(ticket.session_id, 'A real question')
			assert chats.label(ticket.session_id) == ticket.history[-1]['text']
		assert chats.runs == 0


@sync
async def test_nothing_is_named_with_the_local_model(path, monkeypatch):
	monkeypatch.setattr(config, '_config', replace(config.get_config(), local=True))
	async with Chats(path) as chats:
		await chats.say('', 'Hi')
		assert chats.runs == 0


# -- the owner's names --


@sync
async def test_a_chat_the_owner_named_never_gets_a_run(path):
	async with Chats(path) as chats:
		ticket = chats.begin('', 'Hi')
		chats.rename(ticket.session_id, 'Mine')
		await chats.end(ticket)
		for _ in range(3):
			await chats.say(ticket.session_id, 'More')
		assert (chats.label(ticket.session_id), chats.runs) == ('Mine', 0)
	async with Chats(path) as chats:
		await chats.say(ticket.session_id, 'After a restart')
		assert (chats.label(ticket.session_id), chats.runs) == ('Mine', 0)


@sync
async def test_what_the_owner_does_during_a_run_stands(path):
	go = asyncio.Event()

	async def slow(turn, io):
		await go.wait()
		yield TextDelta('m', 0, 'Named by BT')
		yield TurnEnd('completed')

	async with Chats(path, slow) as chats:
		named, gone = await chats.say('', 'one'), await chats.say('', 'two')
		assert chats.runs == 2
		chats.rename(named, 'Mine')
		Commands(chats.store).run(MAC, 'd1', 'delete_conversation', {'session_id': gone})
		go.set()
		await chats.quiet()
		assert chats.label(named) == 'Mine'
		assert [s['id'] for s in chats.store.list_sessions()] == [named]


@sync
async def test_renaming(path):
	async with Chats(path) as chats:
		sid = await chats.say('', 'Hi')
		assert chats.rename(sid, '  My \n own  ', 'r1') == {'session_id': sid, 'title': 'My own'}
		chats.rename(sid, 'Later')
		chats.rename(sid, '  My \n own  ', 'r1')  # the acknowledgement was lost
		assert chats.label(sid) == 'Later'
		[entry] = feed(chats.store)
		assert (entry['revision'], entry['state']) == (3, {'title': 'Later'})
		for bad in ('', ' \n', 'x' * 81):
			with pytest.raises(ValidationError):
				chats.rename(sid, bad)
		with pytest.raises(DirectError) as refused:
			chats.rename('gone', 'Mine')
		assert refused.value.code == 'not_found'
		Commands(chats.store).run(MAC, 'd1', 'delete_conversation', {'session_id': sid})
		[entry] = feed(chats.store)
		assert entry['deleted'] and entry['revision'] == 4


def test_the_feed_survives_a_chat_that_an_older_server_deleted(path):
	store = TranscriptStore(path)
	with store.transaction() as conn:
		changes.record(conn, 'chat', 'gone', 1)
	assert feed(store)[0]['state'] is None
	store.close()


# -- the run itself --


@sync
async def test_a_long_message_is_cut_at_both_ends(path):
	async with Chats(path) as chats:
		await chats.say('', 'START ' + 'x' * 50_000 + ' END')
		[turn] = chats.providers['claude'].turns
		assert 'START' in turn.text and 'END' in turn.text and len(turn.text) < 4_000


@pytest.mark.parametrize('said, title', [
	('Haiku about rain', 'Haiku about rain'),
	(' "Haiku  about\nrain." ', 'Haiku about rain'),
	('Meaning of "saudade"', 'Meaning of "saudade"'),
	('Washington D.C.', 'Washington D.C.'),
	('x' * 200, 'x' * 80),
	('', ''),
])
def test_what_the_model_said_becomes_one_short_line(said, title):
	assert titler.clean(said) == title


def test_claude_gets_no_tools_no_bt_prompt_and_keeps_no_session():
	conv = titler.one_off('claude')
	server, allowed = bt_mcp_server(conv, lambda: TurnIO())
	options = claude_options(conv, None, server, allowed, ask_owner(None))
	assert (options.system_prompt, options.model, options.effort) == (titler.INSTRUCTIONS, 'haiku', 'low')
	assert (options.tools, allowed) == ([], [])
	assert options.extra_args == {'no-session-persistence': None, 'no-chrome': None}


def test_codex_gets_no_tools_no_bt_prompt_and_keeps_no_session(path, monkeypatch, tmp_path):
	log = use_fixture(monkeypatch, tmp_path, 'text')
	monkeypatch.setattr(config, '_config', replace(
		config.get_config(), codex_bin=FAKE_CODEX, codex_home=str(tmp_path / 'home'), codex_cwd=str(tmp_path / 'cwd'),
	))

	@sync
	async def go():
		async with Chats(path) as chats:
			chats.titler._provider = job_runner.own_provider
			sid = await chats.say('', 'Hi', provider='codex')
			while chats.label(sid) == 'Hi':
				await asyncio.sleep(0.02)
	go()
	[start] = [frame['params'] for frame in sent(log, 'thread/start')]
	assert (start['baseInstructions'], start['model'], start['ephemeral']) == (titler.INSTRUCTIONS, 'gpt-6-luna', True)
	assert 'mcp_servers' not in start['config']
	assert sent(log, 'turn/start')[0]['params']['effort'] == 'low'
