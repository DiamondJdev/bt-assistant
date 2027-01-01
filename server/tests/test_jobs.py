"""Delegated jobs, on disposable data and fake providers."""

import asyncio
import hashlib
import json
import sqlite3
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bt import config, job_runner
from bt.action_runner import NotDone
from bt.gateway import chat_ws, gateway, mcp
from bt.gateway import direct as direct_gateway
from bt.llm import turns
from bt.llm.claude import ask_owner
from bt.llm.claude_tools import bt_mcp_server
from bt.llm.codex import CodexSession
from bt.llm.codex_rpc import APP_SERVER, FILES_SERVER, default_argv
from bt.llm.provider import Conversation, Failure, TextDelta, TurnEnd, TurnIO
from bt.llm.status import ProviderStatus
from bt.llm.tokens import TOKENS, Caller
from bt.tools import registry
from bt.tools.registry import ToolFailure, ToolSpec
from bt.transcript import actions, attachments, changes, jobs
from bt.transcript.commands import Commands
from bt.transcript.direct import DirectError, DirectTurns, Fork
from bt.transcript.store import TranscriptStore
from fakes.codex_replay import FAKE_CODEX, sent, use_fixture
from fakes.job_rig import MAC, Rig, calls, fails, hangs, reply, script, sync
from fakes.provider import FakeProvider
from test_actions import Ledger

@pytest.fixture(autouse=True)
def ledger_tool(monkeypatch):
	"""A tool that changes something, so a job has to ask before it runs."""
	async def never(ctx, **args):
		raise AssertionError('a job ran this without asking')
	registry.load_builtins()
	spec = ToolSpec('ledger', 'Write.', {'n': {'type': 'string'}}, ('n',), never, None, 5.0, needs_approval=True)
	monkeypatch.setitem(registry._REGISTRY, 'ledger', spec)


@pytest.fixture
def path(tmp_path):
	return str(tmp_path / 'bt.db')


@pytest.fixture
def ledger(tmp_path):
	return Ledger(tmp_path / 'ledger.json')


# -- delegating --


@sync
async def test_a_job_runs_and_its_result_joins_the_conversation(path, ledger):
	async with Rig(path, ledger, claude=[reply('Nine questions.')]) as rig:
		sid = rig.chat('Interviews?', 'Two left.')
		job = rig.delegate(sid, 'Research them')
		await rig.reaches(job, 'completed')
		done = rig.job(job)
		assert done['outcome'] == 'Nine questions.'
		last = rig.store.history(sid)[-1]
		assert (last.role, last.compute, last.id) == ('bt', 'claude', done['result_turn_id'])
		assert 'Nine questions.' in last.text and 'Research them' in last.text
		[session] = rig.providers['claude'].sessions
		assert session.closed and rig.providers['claude'].opened == [None]
		assert rig.store.native_ref(sid, 'claude') is None  # its own session, never the conversation's


@sync
async def test_a_repeated_delegation_is_the_same_job(path, ledger):
	async with Rig(path, ledger, claude=[reply('Done.')]) as rig:
		sid = rig.chat('Hi')
		turn = rig.store.history(sid)[-1].id
		first = rig.delegate(sid, turn=turn, request='r1')
		await rig.reaches(first, 'completed')
		assert rig.delegate(sid, turn=turn, request='r1') == first  # the acknowledgement was lost
		assert Commands(rig.store).receipt(MAC, 'r1').result['job_id'] == first
		await rig.quiet()
		assert len(rig.providers['claude'].turns) == 1


@sync
async def test_a_job_can_open_the_conversation_it_belongs_to(path, ledger):
	async with Rig(path, ledger, claude=[reply('Nine questions.')]) as rig:
		args = {'session_id': '', 'branch_id': 'main', 'turn_id': '', 'instruction': 'Research the interviews', 'provider': 'claude'}
		made = rig.command('delegate', args, 'r1')
		assert rig.command('delegate', args, 'r1') == made  # the acknowledgement was lost
		await rig.reaches(made['job_id'], 'completed')
		assert [(t.role, t.input_mode) for t in rig.store.history(made['session_id'])] == [('user', 'text'), ('bt', None)]
		assert rig.texts(made['session_id'])[0] == 'Research the interviews'
		[listed] = rig.store.list_sessions()
		assert (listed['id'], listed['label'], listed['provider']) == (made['session_id'], 'Research the interviews', 'claude')
		with rig.store.transaction() as conn:
			assert f"{made['session_id']}/main" in [e['id'] for e in changes.page(conn, '', 0).entries if e['kind'] == 'branch']


def attach(store, sid, turn, name, media_type, data):
	digest = hashlib.sha256(data).hexdigest()
	attachments.write(store.attachments / digest, data)
	with store.transaction() as conn:
		conn.execute("INSERT INTO attachments VALUES (?, 'mac', ?, ?, ?, ?, ?, 'ready', 1, 0)", (name, sid, name, media_type, len(data), digest))
		conn.execute('INSERT INTO turn_attachments VALUES (?, ?, 0)', (turn, name))


@sync
async def test_a_job_reads_the_files_of_the_messages_before_it(path, ledger):
	async with Rig(path, ledger, claude=[reply('Read.')]) as rig:
		sid = rig.chat('Notes', 'Thanks', 'Later')
		first, _, later = [t.id for t in rig.store.history(sid)]
		attach(rig.store, sid, first, 'big.txt', 'text/plain', b'x' * 600_000)
		attach(rig.store, sid, first, 'notes.txt', 'text/plain', b'marmalade')
		attach(rig.store, sid, first, 'circle.png', 'image/png', b'png')
		attach(rig.store, sid, later, 'later.txt', 'text/plain', b'SECRET')
		await rig.reaches(rig.delegate(sid, turn=first), 'completed')
		[turn] = rig.providers['claude'].turns
		assert [f.name for f in turn.files] == ['notes.txt'] and turn.files[0].data == b'marmalade'
		# What it can't open is named, so it can say so instead of guessing.
		assert 'big.txt, circle.png' in turn.note and 'later.txt' not in turn.note + turn.preamble


@pytest.mark.parametrize('change', [
	{'session_id': ''}, {'session_id': '', 'turn_id': '', 'branch_id': 'gone'}, {'turn_id': ''},
	{'turn_id': 'gone'}, {'branch_id': 'gone'}, {'session_id': 'gone'}, {'instruction': '  '}, {'provider': 'gpt'}])
def test_a_bad_delegation_saves_nothing(path, ledger, change):
	rig = Rig(path, ledger)
	sid = rig.chat('Hi')
	args = {'session_id': sid, 'branch_id': 'main', 'turn_id': rig.store.history(sid)[0].id, 'instruction': 'Go', 'provider': 'claude', **change}
	with pytest.raises((DirectError, ValueError)):
		rig.command('delegate', args, 'r1')
	with rig.store.transaction() as conn:
		assert conn.execute('SELECT COUNT(*) FROM jobs').fetchone()[0] == 0
		assert conn.execute('SELECT COUNT(*) FROM sessions').fetchone()[0] == 1
	with pytest.raises(DirectError):
		Commands(rig.store).receipt(MAC, 'r1')
	rig.store.close()


def test_a_job_commits_with_its_receipt_or_not_at_all(path, ledger):
	rig = Rig(path, ledger)
	sid = rig.chat('Hi')
	rig.store._conn.execute("CREATE TRIGGER stop BEFORE INSERT ON command_receipts BEGIN SELECT RAISE(ABORT, 'disk'); END")
	with pytest.raises(sqlite3.Error):
		rig.delegate(sid)
	assert jobs.open_ids(rig.store) == []
	rig.store.close()


@pytest.mark.parametrize('state, to, ok', [
	('queued', 'running', True), ('queued', 'completed', False), ('completed', 'running', False), ('cancelled', 'running', False),
	('failed', 'running', False), ('settling', 'completed', True), ('running', 'completed', False), ('needs_review', 'running', True)])
def test_only_the_contracts_moves_are_allowed(path, ledger, state, to, ok):
	rig = Rig(path, ledger)
	job = rig.delegate(rig.chat('Hi'))
	with rig.store.transaction() as conn:
		conn.execute('UPDATE jobs SET state = ?', (state,))
		if ok:
			jobs.move(conn, jobs.find(conn, job), to)
		else:
			with pytest.raises(ValueError):
				jobs.move(conn, jobs.find(conn, job), to)
	rig.store.close()


# -- what a job can read --


@sync
async def test_a_job_reads_its_branch_up_to_its_turn_and_nothing_else(path, ledger):
	async with Rig(path, ledger) as rig:
		other = rig.chat('SECRET-OTHER')
		sid = rig.chat('first', 'answer', 'second', 'SECRET-LATER')
		direct, history = DirectTurns(rig.store), rig.store.history(sid)
		sibling = direct.begin(sid, 'fork', 2, 'claude', 'SECRET-SIBLING', MAC, fork=Fork(history[1].id))
		direct.finish(sibling.turn_id, sibling.revision, 'completed', 'x', None)
		reads = [('bt_conversation_read', {'at': at, 'count': 50}) for at in (3, 4, 1)]
		script(rig, calls(rig, *reads))
		job = rig.delegate(sid, turn=history[2].id)
		await rig.reaches(job, 'completed')
		[turn] = rig.providers['claude'].turns
		seen = '\n'.join([turn.preamble, turn.text, turn.note, *rig.said])
		assert 'first' in turn.preamble and 'second' in turn.preamble and 'second' in rig.said[0]
		assert 'SECRET' not in seen
		assert rig.said[1] == 'There is no message 4. This conversation has messages 1 to 3.'
		assert other not in seen


@sync
async def test_a_job_on_another_version_reads_that_one(path, ledger):
	async with Rig(path, ledger, claude=[reply('Done.')]) as rig:
		sid = rig.chat('first', 'answer', 'SECRET-MAIN')
		direct = DirectTurns(rig.store)
		ticket = direct.begin(sid, 'fork', 2, 'claude', 'mine', MAC, fork=Fork(rig.store.history(sid)[1].id))
		direct.finish(ticket.turn_id, ticket.revision, 'completed', 'ok', None)
		job = rig.delegate(sid, branch=ticket.branch_id)
		await rig.reaches(job, 'completed')
		[turn] = rig.providers['claude'].turns
		assert 'mine' in turn.preamble and 'first' in turn.preamble and 'SECRET' not in turn.preamble
		assert 'Done.' in rig.texts(sid, ticket.branch_id)[-1] and rig.texts(sid)[-1] == 'SECRET-MAIN'


@sync
async def test_a_job_knows_only_the_actions_from_before_it_or_its_own(path, ledger):
	async with Rig(path, ledger, claude=[reply('Done.')]) as rig:
		pitch = actions.propose(rig.store, 'bt', 'T', 'Want?', [actions.Proposal('ledger', {}, 'EARLIER')])
		direct = DirectTurns(rig.store)
		ticket = direct.begin(pitch, 'r', 1, 'claude', 'Hm', MAC)
		with rig.store.transaction() as conn:
			actions.insert_action(conn, pitch, 1, actions.Proposal('ledger', {}, 'LATER'), time.time() + 5)
		asked = []
		rig.store._conn.set_trace_callback(lambda sql: asked.append(sql) if 'job_id, created_at FROM actions' in sql else None)
		await rig.reaches(rig.delegate(pitch, turn=ticket.turn_id), 'completed')
		assert asked == []  # not one more question per action
		note = rig.providers['claude'].turns[0].note
		assert 'EARLIER' in note and 'LATER' not in note


# -- the result --


@sync
async def test_a_result_waits_for_the_open_turn_and_stays_unseen_by_its_provider(path, ledger):
	async with Rig(path, ledger, claude=[reply('RESULT')]) as rig:
		sid, direct = rig.chat('Hi', 'Hello'), DirectTurns(rig.store)
		job = rig.delegate(sid)
		open_turn = direct.begin(sid, 'r1', 2, 'claude', 'Meanwhile', MAC)
		await rig.reaches(job, 'completed')
		assert rig.job(job)['outcome'] == 'RESULT' and rig.job(job)['result_turn_id'] is None
		receipt = direct.finish(open_turn.turn_id, open_turn.revision, 'completed', 'Reply', 'native')
		await rig.until(lambda: rig.job(job)['result_turn_id'])
		assert receipt.revision == 4 and rig.store.turn_count(sid) == 5
		following = direct.begin(sid, 'r2', 5, 'claude', 'And?', MAC)
		assert (following.resume_ref, following.seen_revision) == ('native', 4)
		assert 'RESULT' in following.history[-2]['text']


@pytest.mark.parametrize('end', ['cancel', 'fail', 'lease'])
@sync
async def test_a_turn_that_ends_without_a_reply_also_lets_the_result_in(path, ledger, end):
	async with Rig(path, ledger, claude=[reply('RESULT')]) as rig:
		sid, direct = rig.chat('Hi'), DirectTurns(rig.store)
		job = rig.delegate(sid)
		if end == 'lease':
			with rig.store.conversation(sid):
				await rig.reaches(job, 'completed')
				assert rig.job(job)['result_turn_id'] is None
		else:
			ticket = direct.begin(sid, 'r1', 1, 'claude', 'x', MAC)
			await rig.reaches(job, 'completed')
			assert rig.job(job)['result_turn_id'] is None
			direct.cancel(ticket.turn_id) if end == 'cancel' else direct.finish(ticket.turn_id, 2, 'failed', '', None)
		await rig.until(lambda: rig.job(job)['result_turn_id'])
		assert sum('RESULT' in text for text in rig.texts(sid)) == 1


# -- crashes --


def _last_process(path, ledger, work, **options):
	"""Runs `work` in a process that then dies without tidying up its database."""
	async def go():
		rig = Rig(path, ledger, **options)
		try:
			return await work(rig)
		finally:
			for task in asyncio.all_tasks() - {asyncio.current_task()}:
				task.cancel()
			rig.store.close()
	return asyncio.run(asyncio.wait_for(go(), 20))


def test_a_crash_before_dispatch_starts_one_job(path, ledger):
	async def intent_only(rig):
		sid = rig.chat('Hi')
		turn = rig.store.history(sid)[0].id
		return sid, turn, rig.delegate(sid, turn=turn, request='r1')  # nothing was started, so nothing dispatches
	sid, turn, job = _last_process(path, ledger, intent_only)

	@sync
	async def restarted():
		async with Rig(path, ledger, claude=[reply('Done.')]) as rig:
			assert rig.delegate(sid, turn=turn, request='r1') == job
			await rig.reaches(job, 'completed')
			assert len(rig.providers['claude'].turns) == 1
			assert rig.job(job)['result_turn_id'] and len(rig.texts(sid)) == 2
	restarted()

	@sync
	async def once_more():
		async with Rig(path, ledger) as rig:
			await rig.quiet()
			assert len(rig.texts(sid)) == 2 and rig.providers['claude'].turns == []
	once_more()


def test_a_crash_while_the_provider_runs_starts_it_again(path, ledger):
	async def dies(rig):
		async with asyncio.timeout(10):
			rig.approvals.start()
			rig.runner.start()
			job = rig.delegate(rig.chat('Hi'))
			await rig.until(lambda: rig.providers['claude'].turns)
			assert rig.job(job)['state'] == 'running'
			return job
	job = _last_process(path, ledger, dies, claude=[hangs])

	@sync
	async def restarted():
		async with Rig(path, ledger, claude=[reply('Done.')]) as rig:
			assert rig.job(job)['state'] == 'running'
			await rig.reaches(job, 'completed')
			assert sum('Done.' in t for t in rig.texts(rig.job(job)['session_id'])) == 1
	restarted()


def _dies_in_the_effect(path, ledger):
	"""The job asked, the owner accepted, the effect happened, and BT died before saving that."""
	async def dies(rig):
		rig.approvals.start()
		rig.runner.start()
		script(rig, calls(rig, ('ledger', {'n': 'a'})))
		job = rig.delegate(rig.chat('Hi'))
		await rig.reaches(job, 'paused')
		[action] = rig.actions('proposed')
		ledger.crash_on = 'after'
		rig.decide('approve', action.id)
		await rig.until(lambda: ledger.effects)
		assert rig.actions('running')
		return job, action.id
	found = _last_process(path, ledger, dies)
	ledger.crash_on = None
	return found


def test_a_crash_after_the_effect_is_settled_before_the_provider_starts_again(path, ledger):
	job, action = _dies_in_the_effect(path, ledger)

	@sync
	async def restarted():
		async with Rig(path, ledger) as rig:
			states = []

			async def finishes(turn, io):
				states.append(actions.get(rig.store, action).state)
				rig.said = [await rig.tools()['ledger'].run({'n': 'a'})]  # a forgetful model asks again
				yield TextDelta('m', 0, 'Wrote it.')
				yield TurnEnd('completed')
			script(rig, finishes)
			await rig.reaches(job, 'completed')
			assert states == ['succeeded'] and ledger.effects == [action]
			assert 'succeeded' in rig.said[0] and len(rig.actions()) == 1
			assert 'succeeded: ledger n=a' in rig.providers['claude'].turns[0].note
			assert sum('Wrote it.' in t for t in rig.texts(rig.job(job)['session_id'])) == 1
	restarted()


def test_an_effect_nobody_can_confirm_stops_the_job_for_review(path, ledger):
	job, action = _dies_in_the_effect(path, ledger)

	@sync
	async def restarted():
		async with Rig(path, ledger, operation=ledger.operation(lookup=None)) as rig:
			await rig.reaches(job, 'needs_review')
			assert rig.job(job)['reason'] and rig.providers['claude'].turns == [] and ledger.effects == [action]
			assert rig.cancel(job)['state'] == 'cancelled'  # the owner has seen it
			await rig.reaches(job, 'cancelled')
			assert actions.get(rig.store, action).state == 'uncertain'
	restarted()


def test_a_later_check_lets_a_reviewed_job_go_on(path, ledger):
	job, action = _dies_in_the_effect(path, ledger)

	@sync
	async def restarted():
		away = [True]

		async def lookup(asked):
			if away[0]:
				raise OSError('offline')
			return await ledger.lookup(asked)
		async with Rig(path, ledger, claude=[reply('Done.')], operation=ledger.operation(lookup=lookup)) as rig:
			await rig.reaches(job, 'needs_review')
			away[0] = False
			rig.approvals.actions.kick()
			await rig.reaches(job, 'completed')
			assert ledger.effects == [action]
	restarted()


# -- approvals --


@sync
async def test_a_change_waits_for_the_owner_and_the_job_goes_on_with_its_outcome(path, ledger):
	async with Rig(path, ledger) as rig:
		script(rig, calls(rig, ('ledger', {'n': 'a'}), then='FINDINGS'), reply('All done.'))
		sid = rig.chat('Hi')
		job = rig.delegate(sid)
		await rig.reaches(job, 'paused')
		assert rig.job(job)['reason'] == jobs.APPROVAL and ledger.effects == []
		[action] = rig.actions('proposed')
		assert action.job_id == job and rig.job(job)['last_tool'] == 'ledger' and rig.job(job)['steps'] == 1
		assert [a['branch_id'] for a in rig.store.linked_actions(sid)] == ['main']
		assert [r.id for r in rig.approvals.pending()] == [action.id]  # other clients can answer it too
		rig.decide('approve', action.id)
		await rig.reaches(job, 'completed')
		assert ledger.effects == [action.id]
		second = rig.providers['claude'].turns[1]
		assert 'FINDINGS' in second.text and 'succeeded: ledger n=a (Written.)' in second.note
		assert len(rig.providers['claude'].sessions) == 2 and 'All done.' in rig.texts(sid)[-1]


@sync
async def test_an_outcome_that_changes_during_an_attempt_starts_another(path, ledger):
	async with Rig(path, ledger) as rig:
		tries = []

		async def flaky(action):
			tries.append(action.id)
			if len(tries) == 1:
				raise NotDone('Full.')
			return await ledger.run(action)
		rig.approvals.actions._find_for_job = lambda kind: ledger.operation(run=flaky)

		async def told_it_failed(turn, io):
			rig.decide('approve', rig.actions('failed')[0].id)
			await rig.until(lambda: rig.actions('succeeded'))
			yield TextDelta('m', 0, 'I could not save it.')
			yield TurnEnd('completed')
		script(rig, calls(rig, ('ledger', {'n': 'a'})), told_it_failed, reply('Saved.'))
		job = rig.delegate(rig.chat('Hi'))
		await rig.reaches(job, 'paused')
		rig.decide('approve', rig.actions('proposed')[0].id)
		await rig.reaches(job, 'completed')
		assert rig.job(job)['outcome'] == 'Saved.' and 'succeeded' in rig.providers['claude'].turns[2].note


@sync
async def test_a_declined_change_is_told_to_the_job_and_not_asked_again(path, ledger):
	async with Rig(path, ledger) as rig:
		ask = ('ledger', {'n': 'a'})
		script(rig, calls(rig, ask), calls(rig, ask, then='Then no.'))
		job = rig.delegate(rig.chat('Hi'))
		await rig.reaches(job, 'paused')
		rig.decide('decline', rig.actions('proposed')[0].id)
		await rig.reaches(job, 'completed')
		assert 'declined' in rig.said[-1] and len(rig.actions()) == 1 and ledger.effects == []


@sync
async def test_a_grant_taken_away_after_approval_stops_the_change(path, ledger):
	async with Rig(path, ledger) as rig:
		script(rig, calls(rig, ('ledger', {'n': 'a'})), reply('Could not.'))
		job = rig.delegate(rig.chat('Hi'))
		await rig.reaches(job, 'paused')
		ledger.refusal = 'The ledger is turned off.'
		rig.decide('approve', rig.actions('proposed')[0].id)
		await rig.reaches(job, 'completed')
		assert ledger.effects == [] and 'cancelled: ledger n=a (The ledger is turned off.)' in rig.providers['claude'].turns[1].note


@sync
async def test_a_changed_source_needs_a_new_yes_for_the_same_job(path, ledger):
	op = ledger.operation(source=ledger.current)
	async with Rig(path, ledger, operation=op) as rig:
		script(rig, calls(rig, ('ledger', {'n': 'a'})), reply('Done.'))
		job = rig.delegate(rig.chat('Hi'))
		await rig.reaches(job, 'paused')
		[action] = rig.actions('proposed')
		with rig.store.transaction() as conn:
			conn.execute("UPDATE actions SET source_revision = 'v1'")
		ledger.source = 'v2'
		rig.decide('approve', action.id)
		await rig.until(lambda: rig.actions('superseded'))
		await rig.reaches(job, 'paused')
		[again] = rig.actions('proposed')
		assert again.job_id == job and ledger.effects == []
		rig.decide('approve', again.id)
		await rig.reaches(job, 'completed')
		assert ledger.effects == [again.id]
		assert steps(rig, job) == [('tool', 'ledger', True)]  # the one it was asked again as


def test_a_jobs_tools_do_not_depend_on_the_agents_token(monkeypatch):
	from bt.action_runner import tool_operation
	assert tool_operation('memory_write').refusal()
	assert tool_operation('memory_write', by_agent=False).refusal() is None
	monkeypatch.setattr(config, '_config', replace(config.get_config(), tools_enabled=False))
	assert tool_operation('memory_write', by_agent=False).refusal()


# -- cancelling --


@sync
async def test_cancelling_stops_the_provider_and_what_it_had_asked_for(path, ledger):
	async with Rig(path, ledger) as rig:
		async def asks_then_hangs(turn, io):
			await rig.tools()['ledger'].run({'n': 'a'})
			await asyncio.Event().wait()
			yield
		script(rig, asks_then_hangs)
		sid = rig.chat('Hi')
		job = rig.delegate(sid)
		await rig.until(lambda: rig.actions('proposed'))
		tool = rig.tools()['ledger']
		assert isinstance(await tool.run({}), ToolFailure)  # it asked for nothing
		rig.cancel(job)
		assert [a.state for a in rig.actions()] == ['declined']  # at once, in the same commit
		assert 'stopped' in await tool.run({'n': 'b'}) and len(rig.actions()) == 1
		await rig.reaches(job, 'cancelled')
		assert rig.providers['claude'].interrupted == 1 and rig.providers['claude'].sessions[0].closed
		assert len(rig.texts(sid)) == 2 and ledger.effects == []


@sync
async def test_cancelling_tells_inbox_that_an_approved_change_was_not_made(path, ledger):
	async with Rig(path, ledger) as rig:
		script(rig, calls(rig, ('ledger', {'n': 'a'})))
		job = rig.delegate(rig.chat('Hi'))
		await rig.reaches(job, 'paused')
		rig.approvals.actions.kick = lambda: None  # busy with something else
		rig.decide('approve', rig.actions('proposed')[0].id)
		rig.cancel(job)
		await rig.reaches(job, 'cancelled')
		assert rig.texts('inbox')[1:] == ['Yes', f'Not done. {jobs.CANCELLED}'] and ledger.effects == []


@sync
async def test_cancelling_settles_a_change_already_running(path, ledger):
	async with Rig(path, ledger) as rig:
		gate = asyncio.Event()

		async def slow(action):
			await gate.wait()
			return await ledger.run(action)
		rig.approvals.actions._find_for_job = lambda kind: ledger.operation(run=slow)
		script(rig, calls(rig, ('ledger', {'n': 'a'})))
		job = rig.delegate(rig.chat('Hi'))
		await rig.reaches(job, 'paused')
		rig.decide('approve', rig.actions('proposed')[0].id)
		await rig.until(lambda: rig.actions('running'))
		assert rig.cancel(job)['state'] != 'cancelled'
		await asyncio.sleep(0.03)
		assert rig.job(job)['state'] != 'cancelled'
		gate.set()
		await rig.reaches(job, 'cancelled')
		assert [a.state for a in rig.actions()] == ['succeeded'] and len(rig.providers['claude'].turns) == 1


def test_a_cancelled_job_does_not_start_after_a_crash(path, ledger):
	async def dies(rig):
		job = rig.delegate(rig.chat('Hi'))
		with rig.store.transaction() as conn:
			jobs.move(conn, jobs.find(conn, job), 'running')
		assert rig.cancel(job)['state'] == 'running'
		return job
	job = _last_process(path, ledger, dies)

	@sync
	async def restarted():
		async with Rig(path, ledger) as rig:
			await rig.reaches(job, 'cancelled')
			assert rig.providers['claude'].turns == []
	restarted()


def test_cancelling_names_the_revision_and_needs_a_job_that_is_not_over(path, ledger):
	rig = Rig(path, ledger)
	job = rig.delegate(rig.chat('Hi'))
	with pytest.raises(DirectError) as caught:
		rig.command('cancel_job', {'job_id': job, 'revision': 9})
	assert (caught.value.code, caught.value.revision) == ('conflict', 1)
	assert rig.cancel(job) == {'job_id': job, 'revision': 2, 'state': 'cancelled'}
	with pytest.raises(DirectError) as caught:
		rig.cancel(job)
	assert caught.value.code == 'invalid'
	with pytest.raises(DirectError):
		rig.command('cancel_job', {'job_id': 'gone', 'revision': 1})
	rig.store.close()


# -- the steps under its result --


def steps(rig, job):
	"""What the result lists, as the app will read it."""
	turns = rig.store.history(rig.job(job)['session_id'])
	[result] = [t for t in turns if t.id == rig.job(job)['result_turn_id']]
	return [(s['kind'], s['name'], s['worked']) for s in result.steps]


SEARCH, LEDGER = ('memory_search', {'query': 'x'}), ('ledger', {'n': 'a'})
SEARCHED = ('tool', 'memory_search', True)


@pytest.mark.parametrize('verdict, step', [('approve', ('tool', 'ledger', True)), ('decline', ('refused', 'ledger', None))])
@sync
async def test_a_result_lists_every_attempts_steps_and_what_became_of_each_change(path, ledger, verdict, step):
	async with Rig(path, ledger) as rig:
		# A forgetful model asks again, which is no new step.
		script(rig, calls(rig, SEARCH, LEDGER), calls(rig, LEDGER, ('bt_conversation_read', {'at': 'x', 'count': 1})))
		job = rig.delegate(rig.chat('Hi'))
		await rig.reaches(job, 'paused')
		rig.decide(verdict, rig.actions('proposed')[0].id)
		await rig.reaches(job, 'completed')
		assert steps(rig, job) == [SEARCHED, step, ('tool', 'bt_conversation_read', False)]
		assert rig.job(job)['steps'] == 3  # the count a running job shows


@sync
async def test_a_change_that_could_not_be_made_says_so(path, ledger):
	async with Rig(path, ledger) as rig:
		script(rig, calls(rig, LEDGER), reply('Could not.'))
		job = rig.delegate(rig.chat('Hi'))
		await rig.reaches(job, 'paused')
		ledger.refusal = 'The ledger is turned off.'
		rig.decide('approve', rig.actions('proposed')[0].id)
		await rig.reaches(job, 'completed')
		assert steps(rig, job) == [('tool', 'ledger', False)]


@pytest.mark.parametrize('codex_fails', [True, False])
@sync
async def test_steps_from_a_provider_that_failed_stay(path, ledger, codex_fails):
	async with Rig(path, ledger) as rig:
		def searches(key, end):
			async def play(turn, io):
				await rig.tools(key)['memory_search'].run({'query': 'x'})
				yield TextDelta('m', 0, 'Some.')
				yield end
			return play
		crash = TurnEnd('failed', Failure('crashed', 'x', True))
		script(rig, searches('claude', crash))
		script(rig, searches('codex', crash if codex_fails else TurnEnd('completed')), key='codex')
		job = rig.delegate(rig.chat('Hi'))
		await rig.reaches(job, 'failed' if codex_fails else 'completed')
		assert steps(rig, job) == [SEARCHED, SEARCHED]


def test_steps_outlive_a_restart_and_an_unfinished_one_claims_nothing(path, ledger, monkeypatch):
	async def stuck(ctx, **args):
		await asyncio.Event().wait()
	spec = ToolSpec('stuck', 'Waits.', {}, (), stuck, None, 60.0)
	monkeypatch.setitem(registry._REGISTRY, 'stuck', spec)

	async def dies(rig):
		rig.approvals.start()
		rig.runner.start()
		script(rig, calls(rig, SEARCH, ('stuck', {})))
		job = rig.delegate(rig.chat('Hi'))
		await rig.until(lambda: rig.job(job)['last_tool'] == 'stuck')
		return job
	job = _last_process(path, ledger, dies)

	@sync
	async def restarted():
		async with Rig(path, ledger, claude=[reply('Done.')]) as rig:
			await rig.reaches(job, 'completed')
			assert steps(rig, job) == [SEARCHED, ('tool', 'stuck', None)]
	restarted()


def test_a_cancelled_job_lists_a_change_nobody_can_confirm(path, ledger):
	job, _ = _dies_in_the_effect(path, ledger)

	@sync
	async def restarted():
		async with Rig(path, ledger, operation=ledger.operation(lookup=None)) as rig:
			await rig.reaches(job, 'needs_review')
			rig.cancel(job)
			await rig.reaches(job, 'cancelled')
			assert steps(rig, job) == [('unconfirmed', 'ledger', None)]
	restarted()


@sync
async def test_a_change_whose_record_is_gone_is_not_called_done(path, ledger):
	async with Rig(path, ledger) as rig:
		script(rig, calls(rig, LEDGER), reply('Done.'))
		sid = rig.chat('Hi')
		job = rig.delegate(sid)
		await rig.reaches(job, 'paused')
		with rig.store.conversation(sid):  # the result waits for this to end
			rig.decide('decline', rig.actions('proposed')[0].id)
			await rig.reaches(job, 'completed')
			with rig.store.transaction() as conn:
				conn.execute('DELETE FROM actions WHERE job_id = ?', (job,))
		rig.runner.kick()
		await rig.until(lambda: rig.job(job)['result_turn_id'])
		assert steps(rig, job) == [('unconfirmed', 'ledger', None)]


@sync
async def test_a_change_still_running_when_the_result_arrives_is_not_called_failed(path, ledger):
	async with Rig(path, ledger) as rig:
		tries, gate = [], asyncio.Event()

		async def flaky(action):
			tries.append(action.id)
			if len(tries) == 1:
				raise NotDone('Full.')
			await gate.wait()
			return await ledger.run(action)
		rig.approvals.actions._find_for_job = lambda kind: ledger.operation(run=flaky)
		script(rig, calls(rig, LEDGER), reply('Could not.'))
		sid = rig.chat('Hi')
		job = rig.delegate(sid)
		await rig.reaches(job, 'paused')
		with rig.store.conversation(sid):  # the result waits for this to end
			rig.decide('approve', rig.actions('proposed')[0].id)
			await rig.reaches(job, 'completed')
			rig.decide('approve', rig.actions('failed')[0].id)
			await rig.until(lambda: rig.actions('running'))
		rig.runner.kick()
		await rig.until(lambda: rig.job(job)['result_turn_id'])
		assert steps(rig, job) == [('unconfirmed', 'ledger', None)]
		gate.set()
		await rig.until(lambda: rig.actions('succeeded'))


def test_a_job_from_before_steps_still_finishes(path, ledger):
	rig = Rig(path, ledger)
	job = rig.delegate(rig.chat('Hi'))
	rig.store._conn.execute('ALTER TABLE jobs DROP COLUMN step_log')
	rig.store._conn.commit()
	rig.store.close()

	@sync
	async def updated():
		async with Rig(path, ledger, claude=[reply('Done.')]) as rig:
			await rig.reaches(job, 'completed')
			assert steps(rig, job) == []
	updated()


# -- what a job waits for --


@sync
async def test_a_job_that_needs_the_mac_waits_for_that_mac(path, ledger):
	async with Rig(path, ledger, claude=[hangs, reply('Done.')]) as rig:
		job = rig.delegate(rig.chat('Hi'), needs_mac=True)
		assert rig.job(job)['mac_profile'] == MAC
		await rig.reaches(job, 'paused')
		assert rig.job(job)['reason'] == job_runner.MAC_AWAY
		with rig.runner.mac('someone-else'):
			await rig.reaches(job, 'paused')
		assert rig.providers['claude'].turns == []
		with rig.runner.mac(MAC):
			await rig.until(lambda: rig.providers['claude'].turns)
		await rig.reaches(job, 'paused')  # it left in the middle
		assert rig.providers['claude'].interrupted == 1
		with rig.runner.mac(MAC), rig.runner.mac(MAC):
			await rig.reaches(job, 'completed')


@sync
async def test_the_other_provider_takes_over_with_the_same_scope_and_effects(path, ledger):
	async with Rig(path, ledger, codex=[reply('From Codex.')]) as rig:
		script(rig, calls(rig, ('ledger', {'n': 'a'})), fails('usage_limit'))
		job = rig.delegate(rig.chat('one', 'two', 'SECRET'), turn=None)
		await rig.reaches(job, 'paused')
		rig.decide('approve', rig.actions('proposed')[0].id)
		await rig.reaches(job, 'completed')
		[turn] = rig.providers['codex'].turns
		assert 'succeeded: ledger n=a' in turn.note and rig.providers['claude'].turns[1].preamble == turn.preamble
		assert set(rig.tools('codex')) == set(rig.tools('claude'))
		assert rig.job(job)['provider'] == 'codex' and len(ledger.effects) == 1


@sync
async def test_a_failed_provider_keeps_what_waits_for_the_owner(path, ledger):
	async with Rig(path, ledger) as rig:
		async def asks_then_fails(turn, io):
			await rig.tools()['ledger'].run({'n': 'a'})
			yield TurnEnd('failed', Failure('crashed', 'x', True))
		script(rig, asks_then_fails, reply('Done.'))
		job = rig.delegate(rig.chat('Hi'))
		await rig.reaches(job, 'paused')
		assert len(rig.actions('proposed')) == 1 and rig.providers['codex'].turns == []
		rig.decide('approve', rig.actions('proposed')[0].id)
		await rig.reaches(job, 'completed')


@sync
async def test_with_nobody_signed_in_a_job_waits_and_then_goes_on(path, ledger, monkeypatch):
	monkeypatch.setattr(job_runner, 'RETRY_SECS', 0.05)
	async with Rig(path, ledger, claude=[reply('Done.')], ready=()) as rig:
		job = rig.delegate(rig.chat('Hi'))
		await rig.until(lambda: rig.job(job)['state'] == 'paused')
		assert 'signed out' in rig.job(job)['reason']
		revision = rig.job(job)['revision']
		await asyncio.sleep(0.15)
		assert rig.job(job)['revision'] == revision  # asking again isn't news
		rig.ready.add('claude')
		await rig.reaches(job, 'completed')


@sync
async def test_a_job_both_providers_fail_ends_and_says_so_once(path, ledger):
	async with Rig(path, ledger, claude=[fails('other', 'Claude returned an error.')], codex=[fails('crashed', 'KeyError')]) as rig:
		sid = rig.chat('Hi')
		job = rig.delegate(sid)
		await rig.reaches(job, 'failed')
		assert 'KeyError' not in rig.job(job)['outcome'] and len(rig.texts(sid)) == 2


@pytest.mark.parametrize('broken', [fails('other', 'Claude returned an error.'), fails('too_large', 'Too large.')])
@sync
async def test_a_real_failure_ends_a_job_even_when_the_other_provider_is_signed_out(path, ledger, monkeypatch, broken):
	monkeypatch.setattr(job_runner, 'RETRY_SECS', 0.02)
	async with Rig(path, ledger, claude=[broken] * 9, ready=('claude',)) as rig:
		job = rig.delegate(rig.chat('Hi'))
		await rig.until(lambda: rig.job(job)['state'] in ('failed', 'paused'))
		assert rig.job(job)['state'] == 'failed' and rig.job(job)['outcome'] == broken[0].failure.message
		assert len(rig.providers['claude'].turns) == 1


@sync
async def test_a_job_waiting_behind_another_says_so(path, ledger):
	async with Rig(path, ledger) as rig:
		script(rig, calls(rig, ('ledger', {'n': 'a'})), hangs, reply('Then no.'))
		waiting = rig.delegate(rig.chat('Hi'))
		await rig.reaches(waiting, 'paused')
		busy = rig.delegate(rig.chat('Hi'))
		await rig.until(lambda: len(rig.providers['claude'].turns) == 2)
		rig.decide('decline', rig.actions('proposed')[0].id)
		await rig.until(lambda: rig.job(waiting)['reason'] == job_runner.BEHIND)
		rig.cancel(busy)
		await rig.reaches(waiting, 'completed')


@pytest.mark.parametrize('change', [{'tools_enabled': False}, {'local': True}])
@sync
async def test_permissions_are_checked_when_a_job_starts(path, ledger, monkeypatch, change):
	monkeypatch.setattr(config, '_config', replace(config.get_config(), **change))
	async with Rig(path, ledger) as rig:
		job = rig.delegate(rig.chat('Hi'))
		await rig.reaches(job, 'paused')
		assert rig.job(job)['reason'] and rig.providers['claude'].turns == []


@sync
async def test_a_job_that_never_ends_is_stopped(path, ledger, monkeypatch):
	monkeypatch.setattr(job_runner, 'ATTEMPT_SECS', 0.05)
	async with Rig(path, ledger, claude=[hangs], codex=[hangs]) as rig:
		job = rig.delegate(rig.chat('Hi'))
		await rig.reaches(job, 'failed')
		assert rig.providers['claude'].sessions[0].closed


# -- scope inside each provider --


def test_a_jobs_session_gets_exactly_its_own_tools_and_never_asks_live():
	conv = Conversation('job-1', None, tools=())
	assert bt_mcp_server(conv, TurnIO)[1] == []
	denied = asyncio.run(ask_owner(None)('Bash', {'command': 'ls'}, None))
	assert denied.behavior == 'deny'
	turns.LIVE['job-1'] = (conv, TurnIO())
	try:
		assert mcp._tools(Caller('conversation', 'job-1')) == []
	finally:
		turns.LIVE.pop('job-1')

	async def codex():
		provider = type('P', (), {'model': 'm', 'server': None})()
		session = CodexSession(provider, 't', conv)
		session._in_turn = True
		asked = await session.on_request('item/commandExecution/requestApproval', {'command': 'cat bt.sqlite3'})
		return asked
	assert asyncio.run(codex()) == {'decision': 'decline'}


def test_codex_has_no_shell_or_apps_in_a_job():
	locked = ' '.join(default_argv(locked=True))
	for feature in ('shell_tool', 'unified_exec', 'apps'):
		assert f'features.{feature}=false' in locked and f'features.{feature}=false' not in ' '.join(default_argv())
	assert 'agents.enabled=false' in locked


@sync
async def test_a_jobs_token_ends_with_its_attempt(path, ledger):
	tokens = []

	async def issues(turn, io):
		[sid] = [s for s in turns.LIVE]
		tokens.append(TOKENS.issue(sid))
		assert TOKENS.resolve(tokens[0])
		yield TextDelta('m', 0, 'x')
		yield TurnEnd('completed')
	async with Rig(path, ledger, claude=[issues]) as rig:
		await rig.reaches(rig.delegate(rig.chat('Hi')), 'completed')
	assert TOKENS.resolve(tokens[0]) is None and turns.LIVE == {}


# -- the feed --


def test_opening_catches_up_with_jobs_the_feed_missed(path, ledger):
	rig = Rig(path, ledger)
	job = rig.delegate(rig.chat('Hi'))
	rig.store._conn.execute("UPDATE jobs SET revision = 5, state = 'paused'")
	rig.store._conn.commit()
	rig.store.close()
	store = TranscriptStore(path)
	with store.transaction() as conn:
		page = changes.page(conn, '', 0)
	[entry] = [e for e in page.entries if e['kind'] == 'job']
	assert (entry['id'], entry['revision'], entry['state']['state']) == (job, 5, 'paused')
	store.close()


def test_the_app_delegates_and_hears_the_result(monkeypatch):
	db = TranscriptStore(':memory:')
	for target in (gateway, chat_ws):
		monkeypatch.setattr(target, 'store', db)
	monkeypatch.setattr('bt.transcript.store._STORE', db)
	fake = FakeProvider([reply('Done.')], 'claude')

	@asynccontextmanager
	async def provider(key):
		yield fake

	async def ready(key):
		return ProviderStatus(key, True, '1', True, None, 'ready')
	monkeypatch.setattr(job_runner.JOBS, '_provider', provider)
	monkeypatch.setattr(job_runner.JOBS, '_status', ready)
	sid = db.new_session()
	turn = db.add_turn(sid, 'user', 'Hi').id
	with TestClient(gateway.app, base_url='https://testserver') as client, client.websocket_connect('/runtime/v1/ws') as mac:
		mac.send_json({'v': 2, 'type': 'hello', 'profile_id': MAC})
		mac.receive_json()
		mac.send_json({'v': 2, 'type': 'sync', 'epoch': '', 'after': 0})
		mac.receive_json()
		args = {'session_id': sid, 'branch_id': 'main', 'turn_id': turn, 'instruction': 'Go', 'provider': 'claude', 'needs_mac': True}
		mac.send_json({'v': 2, 'type': 'command', 'request_id': 'd1', 'name': 'delegate', 'args': args})
		seen = {}
		while not (seen.get('state') or {}).get('result_turn_id'):
			frame = mac.receive_json()
			for entry in frame.get('entries', []):
				if entry['kind'] == 'job':
					assert entry['revision'] > seen.get('revision', 0)
					seen = entry
		assert seen['state']['state'] == 'completed' and 'answer' not in seen['state']


JOBS = json.loads((Path(__file__).parent / 'fixtures/direct/jobs.json').read_text())


def test_job_frames_match_the_shared_fixture(path, ledger):
	"""The Swift tests read the same file."""
	rig = Rig(path, ledger)
	sid = rig.chat('Hi')
	ids = {sid: 'session-1', rig.store.history(sid)[0].id: 'turn-1'}

	def shared(frame, reverse=False):
		text = json.dumps(frame)
		for real, name in ids.items():
			text = text.replace(name, real) if reverse else text.replace(real, name)
		return json.loads(text)

	def ask(name):
		return direct_gateway._answer(rig.store, MAC, shared(JOBS[name]['send'], reverse=True))
	made = ask('delegate')
	ids[made['result']['job_id']] = 'job-1'
	assert shared(made) == JOBS['delegate']['receive']
	with rig.store.transaction() as conn:
		[entry] = [e for e in changes.page(conn, '', 0).entries if e['kind'] == 'job']
	entry['state'].update(created_at=1000.0, updated_at=1000.0)
	assert shared(entry) == JOBS['entry']
	assert shared(ask('stale')) == JOBS['stale']['receive']
	assert shared(ask('cancel')) == JOBS['cancel']['receive']
	rig.store.close()


def test_codex_runs_a_job_in_an_app_server_of_its_own(path, ledger, monkeypatch, tmp_path):
	log = use_fixture(monkeypatch, tmp_path, 'text')
	monkeypatch.setattr(config, '_config', replace(config.get_config(), codex_bin=FAKE_CODEX, codex_home=str(tmp_path / 'home'), codex_cwd=str(tmp_path / 'cwd')))

	hooks = [len(fns) for server in (APP_SERVER, FILES_SERVER) for fns in server._globals.values()]

	@sync
	async def go():
		rig = Rig(path, ledger, ready=('codex',))
		rig.runner._provider = job_runner.own_provider
		async with rig:
			job = rig.delegate(rig.chat('Hi'), 'Say hello', provider='codex')
			await rig.reaches(job, 'completed')
			assert rig.job(job)['outcome']
			assert not APP_SERVER._running()
	go()
	# Nothing of the attempt stays behind on the servers that outlive it.
	assert [len(fns) for server in (APP_SERVER, FILES_SERVER) for fns in server._globals.values()] == hooks
	[started] = sent(log, 'turn/start')
	assert 'Say hello' in started['params']['input'][0]['text']
