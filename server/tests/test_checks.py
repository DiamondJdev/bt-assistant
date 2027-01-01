"""Scheduled checks: what one reads, when it stays silent, and what it says in Inbox when it doesn't."""

import asyncio
import re
import sqlite3
from dataclasses import replace

import pytest

from bt import checks, config, inbox_reply, job_runner, schedule_drafts
from bt.llm.provider import Failure, TextDelta, ToolItem, TurnEnd
from bt.tools import registry
from bt.tools.registry import ToolSpec
from bt.transcript import actions, changes, inbox, jobs
from bt.transcript.direct import DirectError
from bt.transcript.inbox import INBOX
from bt.transcript.store import TranscriptStore
from fakes.codex_replay import FAKE_CODEX, sent, use_fixture
from fakes.job_rig import Rig, calls, fails, hangs, reply, script, sync
from test_actions import Ledger

ASK = ('ledger', {'n': 'a'})


@pytest.fixture(autouse=True)
def ledger_tool(monkeypatch):
	"""A tool that changes something, so a check has to ask before it runs."""
	async def never(ctx, **args):
		raise AssertionError('a check ran this without asking')
	registry.load_builtins()
	monkeypatch.setitem(registry._REGISTRY, 'ledger', ToolSpec('ledger', 'Write.', {'n': {'type': 'string'}}, ('n',), never, None, 5.0, needs_approval=True))


@pytest.fixture
def path(tmp_path):
	return str(tmp_path / 'bt.db')


@pytest.fixture
def ledger(tmp_path):
	return Ledger(tmp_path / 'ledger.json')


def said(rig):
	"""What the owner reads in Inbox, without the line that opens it."""
	return rig.texts(INBOX)[1:]


def attempts(rig, job):
	with rig.store.transaction() as conn:
		return conn.execute('SELECT attempts FROM jobs WHERE id = ?', (job,)).fetchone()[0]


# -- Inbox's conversation --


def test_the_first_post_opens_the_conversation(path):
	store = TranscriptStore(path)
	with store.transaction() as conn:
		assert inbox.newest(conn) is None
		first = inbox.post(conn, 'One.')
		second = inbox.post(conn, 'Two.')
		assert inbox.newest(conn) == second != first
		[entry] = [e for e in changes.page(conn, '', 0).entries if e['kind'] == 'branch']
	assert entry['state'] == {'session_id': INBOX, 'branch_id': 'main', 'revision': 2}
	assert [(t.role, t.text) for t in store.history(INBOX)] == [('bt', 'One.'), ('bt', 'Two.')]
	assert store.list_sessions() == [] and store.list_sessions('Two') == []  # it has its own screen
	store.close()


def test_inbox_cannot_be_deleted(path, ledger):
	rig = Rig(path, ledger)
	job = rig.check()
	with pytest.raises(DirectError, match="Inbox isn't a chat"):
		rig.command('delete_conversation', {'session_id': INBOX})
	assert rig.job(job)['state'] == 'queued' and len(rig.texts(INBOX)) == 1
	rig.store.close()


# -- what it says --


@sync
async def test_a_check_posts_its_answer_and_nothing_else(path, ledger):
	async with Rig(path, ledger, claude=[reply('Your lease is due tomorrow.')]) as rig:
		job = rig.check(schedule_id='s-1')
		await rig.reaches(job, 'completed')
		done = rig.job(job)
		assert said(rig) == ['Your lease is due tomorrow.'] and done['outcome'] == said(rig)[0]
		assert (done['kind'], done['silent'], done['schedule_id'], done['session_id']) == ('check', 0, 's-1', INBOX)
		last = rig.store.history(INBOX)[-1]
		assert (last.id, last.compute) == (done['result_turn_id'], 'claude')
		assert attempts(rig, job) == 1


@pytest.mark.parametrize('answer, why', [
	('SILENT: only promotions', 'only promotions'), ('silent: Nothing new.', 'Nothing new.'), ('**SILENT:** nothing new', 'nothing new'),
	('**SILENT**: nothing new', 'nothing new'), ('`SILENT: nothing new`', 'nothing new'), ('__SILENT__: nothing new', 'nothing new'), ('`silent`: nothing new', 'nothing new'), ('"SILENT: nothing new"', 'nothing new'), ('SILENT', 'No reason given.'), ('SILENT:', 'No reason given.'),
	('SILENT\n\nOnly promotions.', 'Only promotions.'), ('SILENT. Nothing new.', 'Nothing new.'), ('SILENT - nothing new', 'nothing new'), ('SILENT — nothing new', 'nothing new'),
])
@sync
async def test_a_silent_check_keeps_its_reason_and_posts_nothing(path, ledger, answer, why):
	async with Rig(path, ledger, claude=[reply(answer)]) as rig:
		job = rig.check()
		await rig.reaches(job, 'completed')
		done = rig.job(job)
		assert (done['outcome'], done['silent'], done['result_turn_id']) == (why, 1, None)
		assert said(rig) == []
		assert jobs.open_ids(rig.store) == []  # or it would be taken up for ever


@pytest.mark.parametrize('answer', ['Silent night is on at 8.', 'All quiet. SILENT: no', 'SILENTLY: done'])
def test_an_ordinary_answer_is_not_silence(answer):
	assert checks.silence(answer) is None


@sync
async def test_only_the_last_words_of_a_check_are_its_answer(path, ledger):
	narrated = [TextDelta('m1', 0, 'I will look first.'), ToolItem('memory_search', True), TextDelta('m2', 0, '\n\n'), TextDelta('m2', 2, 'SILENT: nothing new'), TurnEnd('completed')]
	async with Rig(path, ledger, claude=[narrated]) as rig:
		job = rig.check()
		await rig.reaches(job, 'completed')
		assert rig.job(job)['outcome'] == 'nothing new' and said(rig) == []


@sync
async def test_a_failed_check_always_says_which_and_why(path, ledger):
	both = {'claude': [fails('other', 'Claude returned an error.')] * 2, 'codex': [fails('other', 'x')] * 2}
	async with Rig(path, ledger, **both) as rig:
		job = rig.check(schedule_id='gone')
		await rig.reaches(job, 'failed')
		assert said(rig) == ['A scheduled check failed. Claude returned an error.']
		assert rig.job(job)['silent'] == 0 and attempts(rig, job) == 2
		with rig.store.transaction() as conn:
			conn.execute("""INSERT INTO schedules (id, name, instruction, posts_when, provider, timing, next_run, revision, created_at, updated_at)
				VALUES ('s-1', 'Morning mail', 'x', 'x', 'claude', '{"kind": "every", "minutes": 60}', 0, 1, 0, 0)""")
		await rig.reaches(rig.check(schedule_id='s-1'), 'failed')
		assert said(rig)[-1] == '“Morning mail” failed. Claude returned an error.'


@sync
async def test_a_check_that_cannot_reach_a_provider_says_so_once(path, ledger):
	limited = [fails('usage_limit', 'Claude reached its limit.')] * 2
	async with Rig(path, ledger, claude=[*limited, reply('SILENT: nothing')], ready=('claude',)) as rig:
		job = rig.check()
		for turns in (1, 2):
			await rig.until(lambda: len(rig.providers['claude'].turns) == turns and rig.job(job)['state'] == 'paused')
			assert said(rig) == ['A scheduled check is waiting. Claude reached its limit. BT tries again every few minutes.']
			rig.runner._later.pop(job).cancel()
			rig.runner.kick()
		await rig.reaches(job, 'completed')
		assert len(said(rig)) == 1 and rig.job(job)['silent'] == 1


@sync
async def test_a_check_does_not_ask_for_an_answer_it_has(path, ledger):
	async def asks_then_stops(turn, io):
		await rig.tools()['ledger'].run({'n': 'a'})
		for event in fails('usage_limit', 'Limit.'):
			yield event

	async with Rig(path, ledger, claude=[asks_then_stops, reply('SILENT: nothing else')], ready=('claude',)) as rig:
		job = rig.check()
		await rig.reaches(job, 'paused')
		rig.decide('approve', rig.actions('proposed')[0].id)
		await rig.until(lambda: rig.actions('succeeded'))
		rig.runner._later.pop(job).cancel()
		rig.runner.kick()
		await rig.reaches(job, 'completed')
		assert not any('I need your answer' in text for text in said(rig)) and rig.job(job)['silent'] == 1


@pytest.mark.parametrize('running', [True, False])
@sync
async def test_a_check_the_owner_cancelled_says_nothing(path, ledger, running):
	async with Rig(path, ledger, claude=[hangs], ready=('claude',) if running else ()) as rig:
		job = rig.check()
		await rig.until(lambda: rig.providers['claude'].turns if running else rig.job(job)['state'] == 'paused')
		rig.cancel(job)
		before = said(rig)
		await rig.reaches(job, 'cancelled')
		assert said(rig) == before and len(before) == (0 if running else 1) and rig.job(job)['silent'] == 1 and jobs.open_ids(rig.store) == []


# -- what it gets --


@sync
async def test_a_check_gets_the_rules_a_small_model_and_a_little_history(path, ledger):
	async with Rig(path, ledger, claude=[reply('SILENT: nothing')]) as rig:
		with rig.store.transaction() as conn:
			for n in range(100):
				inbox.post(conn, f'Message {n}. ' + 'x' * 400)
		await rig.reaches(rig.check('Look at the mail'), 'completed')
		[conv], [turn] = rig.providers['claude'].conversations, rig.providers['claude'].turns
		assert conv.model == 'sonnet' and checks.RULES in conv.instructions and 'You are BT' in conv.instructions
		assert {'ledger', 'memory_search', 'bt_conversation_read'} <= set(rig.tools())
		assert 'Look at the mail' in turn.text and 'You are working on this in the background' not in turn.text
		assert 'Message 99.' in turn.preamble and 'Message 10.' not in turn.preamble and len(turn.preamble.encode()) <= 8_000


@sync
async def test_a_check_reads_what_was_said_while_it_waited(path, ledger):
	async with Rig(path, ledger, claude=[reply('SILENT: nothing')], ready=()) as rig:
		job = rig.check()
		await rig.reaches(job, 'paused')
		with rig.store.transaction() as conn:
			newest = inbox.post(conn, 'SAID-MEANWHILE')
		rig.ready.add('claude')
		rig.runner._later.pop(job).cancel()
		rig.runner.kick()
		await rig.reaches(job, 'completed')
		assert 'SAID-MEANWHILE' in rig.providers['claude'].turns[0].preamble and rig.job(job)['turn_id'] == newest


def test_a_codex_check_has_bts_tools_and_saves_no_session(path, ledger, monkeypatch, tmp_path):
	log = use_fixture(monkeypatch, tmp_path, 'text')
	monkeypatch.setattr(config, '_config', replace(config.get_config(), codex_bin=FAKE_CODEX, codex_home=str(tmp_path / 'home'), codex_cwd=str(tmp_path / 'cwd')))

	@sync
	async def go():
		rig = Rig(path, ledger, ready=('codex',))
		rig.runner._provider = job_runner.own_provider
		async with rig:
			await rig.reaches(rig.check(provider='codex'), 'completed')
	go()
	[started] = sent(log, 'thread/start')
	assert started['params']['ephemeral'] is True and checks.RULES in started['params']['baseInstructions']
	assert 'bt' in started['params']['config']['mcp_servers'] and 'model' not in started['params']


# -- when it wants to change something --


@sync
async def test_a_check_that_asks_is_over_and_the_question_waits_by_itself(path, ledger):
	async with Rig(path, ledger) as rig:
		script(rig, calls(rig, ASK, then='May I write it down?'), calls(rig, ASK, then='SILENT: already asked'))
		first = rig.check()
		await rig.reaches(first, 'completed')
		assert said(rig) == ['May I write it down?'] and 'starts you again' not in rig.said[0]
		[action] = rig.actions('proposed')
		assert action.job_id == first and [p.id for p in rig.approvals.pending()] == [action.id]
		assert [s['name'] for s in rig.store.history(INBOX)[-1].steps] == []  # asked for, and not done

		# The next one goes ahead, sees the open question and doesn't ask it again.
		second = rig.check()
		await rig.reaches(second, 'completed')
		assert 'already asks for this' in rig.said[-1] and len(rig.actions()) == 1 and rig.job(second)['silent'] == 1
		assert '] ledger n=a (asked ' in rig.providers['claude'].turns[1].note

		rig.decide('approve', action.id)
		await rig.until(lambda: rig.actions('succeeded'))
		await rig.quiet()
		assert ledger.effects == [action.id] and len(rig.providers['claude'].turns) == 2  # nothing starts again
		assert said(rig)[1:] == ["Yes", "Done. Written."]


@sync
async def test_a_check_that_asked_cannot_stay_silent(path, ledger):
	async with Rig(path, ledger) as rig:
		script(rig, calls(rig, ASK, then='SILENT: nothing else'))
		job = rig.check()
		await rig.reaches(job, 'completed')
		assert said(rig) == ['I need your answer on this: ledger n=a.'] and rig.job(job)['silent'] == 0


@sync
async def test_a_provider_that_fails_after_asking_hands_over_to_the_other(path, ledger):
	async def asks_then_fails(turn, io):
		await rig.tools()['ledger'].run({'n': 'a'})
		yield TurnEnd('failed', Failure('crashed', 'x', True))
	async with Rig(path, ledger, claude=[asks_then_fails], codex=[reply('I asked about the ledger.')]) as rig:
		job = rig.check()
		await rig.reaches(job, 'completed')
		assert said(rig) == ['I asked about the ledger.'] and len(rig.actions('proposed')) == 1
		assert rig.providers['codex'].conversations[0].model is None and attempts(rig, job) == 2


@sync
async def test_the_next_check_knows_what_a_silent_one_drafted(path, ledger):
	async with Rig(path, ledger, claude=[reply('SILENT: drafted it'), reply('SILENT: nothing')]) as rig:
		first = rig.check()
		with rig.store.transaction() as conn:
			schedule_drafts.draft(conn, first, 'Mail', 'Look at the mail.', 'always', every_minutes=60)
		await rig.reaches(first, 'completed')
		await rig.reaches(rig.check(), 'completed')
		assert '] Start the schedule Mail (asked ' in rig.providers['claude'].turns[-1].note


@sync
async def test_a_check_gets_what_any_inbox_turn_gets(path, ledger, monkeypatch):
	monkeypatch.setattr(inbox_reply, '_standing', lambda: 'Nothing about sales.')
	async with Rig(path, ledger, claude=[reply('SILENT: nothing')]) as rig:
		with rig.store.transaction() as conn:
			inbox.post(conn, 'Your library book is due.', ts=1_790_000_000.0)
		await rig.reaches(rig.check(), 'completed')
		[turn] = rig.providers['claude'].turns
		assert 'Nothing about sales.' in turn.note and 'There are no open requests.' in turn.note
		assert re.search(r'\(Sep \d+.*\) Your library book is due\.', turn.preamble)
		assert 'library book' in await rig.tools()['search_inbox'].run({'words': 'books'})
		assert not {'decide_request', 'set_standing_instructions'} & set(rig.tools())  # only the owner's words may do that


# -- beside everything else --


@sync
async def test_a_long_job_does_not_hold_up_a_check(path, ledger):
	async with Rig(path, ledger, claude=[hangs, reply('Checked.')]) as rig:
		long = rig.delegate(rig.chat('Hi'))
		await rig.until(lambda: rig.providers['claude'].turns)
		check = rig.check()
		await rig.until(lambda: rig.job(check)['result_turn_id'])
		assert said(rig) == ['Checked.'] and rig.job(long)['state'] == 'running'
		rig.cancel(long)
		await rig.reaches(long, 'cancelled')


def test_a_restart_in_the_middle_of_a_check_posts_once(path, ledger):
	async def dies():
		rig = Rig(path, ledger, claude=[hangs])
		rig.approvals.start()
		rig.runner.start()
		job = rig.check()
		await rig.until(lambda: rig.providers['claude'].turns)
		for task in asyncio.all_tasks() - {asyncio.current_task()}:
			task.cancel()
		rig.store.close()
		return job
	job = asyncio.run(asyncio.wait_for(dies(), 20))

	@sync
	async def restarted():
		async with Rig(path, ledger, claude=[reply('Done.')]) as rig:
			await rig.reaches(job, 'completed')
			assert said(rig) == ['Done.'] and attempts(rig, job) == 2
	restarted()


def test_a_job_from_before_checks_is_a_delegated_one(path, ledger):
	rig = Rig(path, ledger)
	job = rig.delegate(rig.chat('Hi'))
	for column in ('kind', 'silent', 'schedule_id', 'attempts'):
		rig.store._conn.execute(f'ALTER TABLE jobs DROP COLUMN {column}')
	rig.store._conn.commit()
	rig.store.close()
	store = TranscriptStore(path)
	with store.transaction() as conn:
		assert jobs.find(conn, job).kind == 'delegated'
		with pytest.raises(sqlite3.IntegrityError):
			conn.execute('UPDATE jobs SET kind = NULL')
	store.close()


@sync
async def test_a_reply_to_the_owner_goes_before_a_check_that_waits(path, ledger):
	async with Rig(path, ledger, claude=[reply('Hello.'), reply('Mail.')], ready=()) as rig:
		job = rig.check()
		await rig.reaches(job, 'paused')
		with rig.store.transaction() as conn:
			sent = jobs.send(conn, 'Hi', None, None)
		await rig.reaches(sent['job_id'], 'paused')
		rig.ready.add('claude')
		for timer in rig.runner._later.values():
			timer.cancel()
		rig.runner._later.clear()
		rig.runner.kick()
		await rig.reaches(job, 'completed')
		assert said(rig)[-2:] == ['Hello.', 'Mail.']
