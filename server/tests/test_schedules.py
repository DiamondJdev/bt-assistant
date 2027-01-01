"""Schedules: starting what is due exactly once, and turning them on, off and away. On disposable data."""

import asyncio
import logging
import sqlite3
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from bt import job_runner
from bt.gateway import chat_ws, gateway
from bt.llm.status import ProviderStatus
from bt.scheduler import SCHEDULER, Scheduler
from bt.transcript import changes, jobs, schedules
from bt.transcript.inbox import INBOX
from bt.transcript.schedule_timing import Daily, Every
from bt.transcript.schedules import Definition
from bt.transcript.store import TranscriptStore
from fakes.job_rig import Rig, fails, hangs, reply, sync
from test_actions import Ledger

HOUR, START = 3_600.0, 1_800_000_000.0
MAIL = Definition('Morning mail', 'Look at the mail.', 'Only if it needs me.', 'claude', Every(60))
DAILY = replace(MAIL, timing=Daily('07:00', tuple(range(7)), 'UTC'))
SEVEN = 1_800_082_800.0  # 7:00 on the day after START, in UTC
SILENT = reply('SILENT: nothing')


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


def add(store, definition=MAIL, now=START, schedule_id='s-1'):
	with store.transaction() as conn:
		schedules.accept(conn, schedule_id, definition, now)
	return schedule_id


def get(store, schedule_id='s-1'):
	with store.transaction() as conn:
		return schedules.find(conn, schedule_id)


def set_state(store, state, now):
	with store.transaction() as conn:
		return schedules.set_state(conn, schedules.named(conn, 'Morning mail'), state, now)


def started(store):
	with store.transaction() as conn:
		return [row[0] for row in conn.execute("SELECT id FROM jobs WHERE kind = 'check' ORDER BY rowid")]


def look(store, now, times=1):
	"""The loop wakes up. Nothing runs the jobs."""
	for _ in range(times):
		Scheduler(lambda: store, lambda: now).look()


def finish(store, job_id):
	with store.transaction() as conn:
		jobs.move(conn, jobs.find(conn, job_id), 'cancelled')


def feed(store):
	with store.transaction() as conn:
		[entry] = [e for e in changes.page(conn, '', 0).entries if e['kind'] == 'schedule']
	return entry


# -- starting what is due --


def test_a_due_schedule_starts_one_check_and_moves_on(store):
	add(store)
	look(store, START + HOUR - 1)
	assert started(store) == []
	look(store, START + HOUR, times=2)
	[job] = started(store)
	found = get(store)
	assert (found.last_job_id, found.next_run) == (job, START + 2 * HOUR)
	with store.transaction() as conn:
		made = jobs.find(conn, job)
	assert (made.schedule_id, made.session_id, made.provider) == ('s-1', INBOX, 'claude')
	assert 'Look at the mail.' in made.instruction and 'Only if it needs me.' in made.instruction


def test_it_does_not_start_again_while_its_last_job_is_open(store):
	add(store)
	look(store, START + HOUR)
	look(store, START + 2 * HOUR)
	[first] = started(store)
	assert get(store).next_run == START + 2 * HOUR  # still due
	finish(store, first)
	look(store, START + 4.5 * HOUR, times=2)
	assert len(started(store)) == 2 and get(store).next_run == START + 5 * HOUR


def test_a_daily_run_held_up_too_long_is_skipped(store):
	add(store, DAILY)
	look(store, SEVEN)
	finish(store, started(store)[0])
	tomorrow = SEVEN + 86_400
	look(store, tomorrow + 3 * HOUR, times=2)
	assert len(started(store)) == 1 and get(store).next_run == tomorrow + 86_400
	assert get(store).last_job_id == started(store)[0]  # the one that did run
	look(store, tomorrow + 86_400 + 3 * HOUR - 1)
	assert len(started(store)) == 2


def test_an_interval_runs_once_after_a_long_downtime(store):
	add(store)
	back = START + 500 * HOUR + 60
	look(store, back)
	[job] = started(store)
	finish(store, job)
	look(store, back)
	assert started(store) == [job] and get(store).next_run == START + 501 * HOUR


def test_a_deleted_job_does_not_hold_its_schedule_up(store):
	add(store)
	look(store, START + HOUR)
	with store.transaction() as conn:
		conn.execute('DELETE FROM jobs')
	look(store, START + 2 * HOUR)
	assert len(started(store)) == 1


# -- crashes --


def test_a_crash_before_the_run_is_saved_loses_nothing(path):
	store = TranscriptStore(path)
	add(store)
	store._conn.execute("CREATE TRIGGER stop BEFORE UPDATE ON schedules BEGIN SELECT RAISE(ABORT, 'disk'); END")
	with pytest.raises(sqlite3.Error), store.transaction() as conn:
		schedules.run_due(conn, 's-1', START + HOUR)
	assert started(store) == [] and get(store).next_run == START + HOUR
	store._conn.execute('DROP TRIGGER stop')
	store._conn.commit()
	store.close()

	after = TranscriptStore(path)
	look(after, START + HOUR + 30)
	assert len(started(after)) == 1
	after.close()


def test_a_crash_after_the_run_is_saved_starts_nothing_twice(path, ledger):
	before = TranscriptStore(path)
	add(before)
	look(before, START + HOUR)  # and it dies before any job could start
	before.close()

	@sync
	async def restarted():
		async with Rig(path, ledger, claude=[reply('Mail.')]) as rig:
			clock = Scheduler(lambda: rig.store, lambda: START + HOUR + 30, 0.005)
			clock.start()
			[job] = started(rig.store)
			await rig.reaches(job, 'completed')
			await clock.stop()
			assert started(rig.store) == [job] and rig.texts(INBOX)[1:] == ['Mail.']
			assert len(rig.providers['claude'].turns) == 1
	restarted()


# -- the loop --


@sync
async def test_the_loop_looks_at_once_and_then_keeps_looking(path, ledger):
	now = [START + HOUR]
	async with Rig(path, ledger, claude=[SILENT, SILENT]) as rig:
		add(rig.store)
		clock = Scheduler(lambda: rig.store, lambda: now[0], 0.005)
		clock.start()
		assert len(started(rig.store)) == 1
		await rig.reaches(started(rig.store)[0], 'completed')
		await asyncio.sleep(0.03)
		assert len(started(rig.store)) == 1
		now[0] += HOUR
		await rig.until(lambda: len(started(rig.store)) == 2)
		await rig.reaches(started(rig.store)[1], 'completed')
		await clock.stop()
		now[0] += HOUR
		await asyncio.sleep(0.03)
		assert len(started(rig.store)) == 2


def test_one_broken_schedule_does_not_stop_the_others(store, caplog):
	add(store)
	add(store, replace(MAIL, name='SECRET plan'), schedule_id='s-0')
	with store.transaction() as conn:
		conn.execute("""UPDATE schedules SET timing = '{"kind": "moon"}' WHERE id = 's-0'""")
	with caplog.at_level(logging.WARNING):
		look(store, START + HOUR)
	assert len(started(store)) == 1
	assert 's-0' in caplog.text and 'KeyError' in caplog.text and 'SECRET' not in caplog.text


@sync
async def test_the_loop_outlives_a_database_that_cannot_be_read(path, ledger):
	async with Rig(path, ledger, claude=[SILENT]) as rig:
		add(rig.store)
		stores = [lambda: (_ for _ in ()).throw(sqlite3.OperationalError('locked')), *[lambda: rig.store] * 1_000]
		clock = Scheduler(lambda: stores.pop(0)(), lambda: START + HOUR, 0.002)
		clock.start()
		await rig.until(lambda: started(rig.store))
		await rig.quiet()
		await clock.stop()


@sync
async def test_a_check_that_waits_for_a_provider_holds_its_schedule(path, ledger):
	now = [START + HOUR]
	async with Rig(path, ledger, ready=()) as rig:
		add(rig.store)
		clock = Scheduler(lambda: rig.store, lambda: now[0], 0.005)
		clock.start()
		[job] = started(rig.store)
		await rig.reaches(job, 'paused')
		now[0] += 5 * HOUR
		await asyncio.sleep(0.03)
		assert started(rig.store) == [job]
		assert rig.texts(INBOX)[1:] == ['“Morning mail” is waiting. claude is signed out. BT tries again every few minutes.']
		await clock.stop()


@sync
async def test_a_failed_check_names_its_schedule_and_the_next_one_still_runs(path, ledger):
	both = {'claude': [fails('other', 'Claude returned an error.'), reply('Better.')], 'codex': [fails('other')]}
	async with Rig(path, ledger, **both) as rig:
		add(rig.store)
		look(rig.store, START + HOUR)
		await rig.reaches(started(rig.store)[0], 'failed')
		look(rig.store, START + 2 * HOUR)
		await rig.reaches(started(rig.store)[1], 'completed')
		assert rig.texts(INBOX)[1:] == ['“Morning mail” failed. Claude returned an error.', 'Better.']


def test_the_server_starts_what_is_due_and_stops_looking_with_it(store, monkeypatch):
	async def nobody(key):
		return ProviderStatus(key, True, '1', False, None, 'error', message='Signed out.')
	monkeypatch.setattr('bt.transcript.store._STORE', store)
	for target in (gateway, chat_ws):
		monkeypatch.setattr(target, 'store', store)
	monkeypatch.setattr(job_runner.JOBS, '_status', nobody)
	monkeypatch.setattr(store, 'close', lambda: None)  # the fixture does that
	add(store, now=0.0)  # due for years
	with TestClient(gateway.app, base_url='https://testserver'):
		assert len(started(store)) == 1 and SCHEDULER._task
	assert SCHEDULER._task is None


# -- on, paused and deleted --


def test_a_paused_schedule_does_not_run_and_resuming_fires_nothing_at_once(store):
	add(store)
	set_state(store, 'paused', START + 10)
	look(store, START + 50 * HOUR)
	assert started(store) == [] and get(store).paused
	set_state(store, 'on', START + 50 * HOUR + 600)
	look(store, START + 50 * HOUR + 600)
	assert started(store) == [] and get(store).next_run == START + 51 * HOUR + 600
	# Turning on one that is on doesn't put off its next run.
	set_state(store, 'on', START + 51 * HOUR)
	assert get(store).next_run == START + 51 * HOUR + 600


@pytest.mark.parametrize('state', ['paused', 'deleted'])
@sync
async def test_a_run_already_going_is_not_stopped(path, ledger, state):
	async def answers_later(turn, io):
		await gate.wait()
		for event in reply('Mail.'):
			yield event
	gate = asyncio.Event()
	async with Rig(path, ledger, claude=[answers_later]) as rig:
		add(rig.store)
		look(rig.store, START + HOUR)
		await rig.until(lambda: rig.providers['claude'].turns)
		set_state(rig.store, state, START + HOUR)
		gate.set()
		await rig.reaches(started(rig.store)[0], 'completed')
		assert rig.texts(INBOX)[1:] == ['Mail.']


def test_days_missed_do_not_lose_the_run_that_is_an_hour_late(store):
	add(store, DAILY)
	look(store, SEVEN + 2 * 86_400 + HOUR, times=2)
	assert len(started(store)) == 1 and get(store).next_run == SEVEN + 3 * 86_400


@sync
async def test_a_check_still_waiting_for_a_provider_goes_with_its_schedule(path, ledger):
	async with Rig(path, ledger, claude=[reply('Mail.')], ready=()) as rig:
		add(rig.store)
		look(rig.store, START + HOUR)
		[job] = started(rig.store)
		await rig.reaches(job, 'paused')
		before = rig.texts(INBOX)
		set_state(rig.store, 'deleted', START + HOUR)
		await rig.reaches(job, 'cancelled')
		assert rig.texts(INBOX) == before and jobs.open_ids(rig.store) == []


@sync
async def test_a_check_still_waiting_for_a_provider_gets_the_change(path, ledger):
	async with Rig(path, ledger, claude=[reply('Mail.')], ready=()) as rig:
		add(rig.store)
		look(rig.store, START + HOUR)
		[job] = started(rig.store)
		await rig.reaches(job, 'paused')
		add(rig.store, replace(MAIL, instruction='Only the bank.', posts_when='Always.'), START + HOUR)
		rig.ready.add('claude')
		rig.runner._later.pop(job).cancel()
		rig.runner.kick()
		await rig.reaches(job, 'completed')
		[turn] = rig.providers['claude'].turns
		assert 'Only the bank.\n\nWhen to post: Always.' in turn.text and MAIL.instruction not in turn.text


def test_deleting_leaves_nothing_but_its_runs(store):
	add(store)
	look(store, START + HOUR)
	set_state(store, 'deleted', START + HOUR)
	look(store, START + 9 * HOUR)
	assert get(store) is None and len(started(store)) == 1
	assert (feed(store)['deleted'], feed(store)['state']) == (True, None)


# -- what is saved --


def test_names_are_one_schedule_whatever_their_case(store):
	add(store)
	changed = replace(MAIL, name='MORNING MAIL', instruction='Only the bank.')
	add(store, changed, START + 60, 's-2')
	found = get(store)
	assert get(store, 's-2') is None and found.definition == replace(changed, name='Morning mail')
	assert found.next_run == START + HOUR  # the same timing keeps its next run


def test_a_new_timing_counts_from_now_and_a_paused_one_stays_paused(store):
	add(store)
	set_state(store, 'paused', START)
	add(store, replace(MAIL, timing=Every(30)), START + HOUR, 's-2')
	assert get(store).paused and get(store).next_run == START + HOUR + 1_800


def test_the_feed_shows_every_change(store):
	add(store)
	first = feed(store)
	assert first['state']['name'] == 'Morning mail' and first['state']['timing'] == {'kind': 'every', 'minutes': 60}
	look(store, START + HOUR)
	set_state(store, 'paused', START + HOUR)
	last = feed(store)
	assert last['revision'] == first['revision'] + 2 and last['state']['paused'] == 1 and last['state']['last_job_id']


def test_opening_catches_up_with_schedules_the_feed_missed(path):
	store = TranscriptStore(path)
	add(store)
	store._conn.execute('UPDATE schedules SET revision = 9')
	store._conn.commit()
	store.close()
	again = TranscriptStore(path)
	assert feed(again)['revision'] == 9
	again.close()
