"""Schedules BT drafts for the owner, and the tools that list, pause and delete the ones there are."""

import asyncio
import json
import time
from dataclasses import replace
from pathlib import Path

import pytest

from bt import config, schedule_drafts
from bt.approvals import AGENT_SESSION, Approvals
from bt.gateway import direct as direct_gateway
from bt.llm.handoff import actions_note
from bt.tools import schedules as tools
from bt.tools.registry import ToolContext, ToolFailure, dispatch_call, load_builtins, specs
from bt.transcript import actions, changes, inbox, jobs, schedules
from bt.transcript.commands import Commands
from bt.transcript.direct import DirectError, DirectTurns
from bt.transcript.pitches import linked
from bt.transcript.schedule_timing import Daily, Every
from bt.transcript.store import TranscriptStore

MAC = 'mac-dev'
DAILY = {'name': 'Morning mail', 'instruction': 'Look at the mail.', 'posts_when': 'Only if it needs me.', 'at': '07:00', 'days': 'weekdays', 'time_zone': 'America/Chicago'}
HOURLY = {**{k: DAILY[k] for k in ('name', 'instruction', 'posts_when')}, 'every_minutes': 60}


@pytest.fixture
def store(tmp_path, monkeypatch):
	db = TranscriptStore(str(tmp_path / 'bt.db'))
	monkeypatch.setattr('bt.transcript.store._STORE', db)
	yield db
	db.close()


def _tool(name, args, session='s1'):
	load_builtins()
	return asyncio.run(dispatch_call(name, json.dumps(args), ToolContext(session, None, None, 'text')))


def _draft(session='s1', base=DAILY, **changed):
	return _tool('draft_schedule', {**base, **changed}, session)


def _pitches(store):
	with store.transaction() as conn:
		entries = changes.page(conn, '', 0).entries
	return [e['state'] for e in entries if e['kind'] == 'pitch'], [e for e in entries if e['kind'] == 'action']


def _decide(store, verdict='approve', which=-1):
	action = _pitches(store)[1][which]
	Commands(store).run(MAC, f"{action['id']}-{action['revision']}", 'decide', {
		'decision': verdict, 'actions': [{'action_id': action['id'], 'revision': action['revision']}],
	})
	return action['id']


def _restarted(store):
	async def go():
		queue = Approvals(store)
		queue.start()
		await queue.actions.idle()
		await queue.stop()
	asyncio.run(go())


def _accept(store, which=-1):
	action = _decide(store, which=which)
	_restarted(store)
	return actions.get(store, action)


def _schedules(store):
	with store.transaction() as conn:
		return schedules.listed(conn)


# -- drafting --


def test_a_draft_does_nothing_until_the_owner_accepts_it(store):
	assert 'Inbox' in _draft()
	[pitch], [action] = _pitches(store)
	assert action['state']['state'] == 'proposed' and pitch['provider'] == 'bt'
	_restarted(store)
	assert _schedules(store) == []
	before = time.time()
	assert _accept(store).state == 'succeeded'
	[made] = _schedules(store)
	assert made.id == action['id'] and not made.paused and made.next_run > before
	assert made.definition == schedules.Definition(
		'Morning mail', 'Look at the mail.', 'Only if it needs me.', 'claude', Daily('07:00', (0, 1, 2, 3, 4), 'America/Chicago')
	)


def test_the_card_has_all_the_owner_accepts(store, monkeypatch):
	monkeypatch.setattr(time, 'time', lambda: 1_798_848_000.0)  # Friday, January 1, 2027 in Chicago
	_draft()
	[pitch], [action] = _pitches(store)
	assert pitch['title'] == 'New schedule: Morning mail' and action['state']['summary'] == 'Start the schedule Morning mail'
	detail = action['state']['detail']
	for words in ('Morning mail', 'Weekdays at 7:00 AM, America/Chicago', 'Look at the mail.', 'Only if it needs me.',
			'If you accept it now, it first runs Monday, January 4 at 7:00 AM.'):
		assert words in detail
	assert pitch['text'].endswith(detail)  # so the app shows it once
	_draft(base=HOURLY, name='Hourly')
	detail = _pitches(store)[1][-1]['state']['detail']
	assert 'Every hour' in detail and 'It first runs an hour after you accept it.' in detail


def test_a_declined_draft_makes_nothing(store):
	_draft()
	_decide(store, 'decline')
	_restarted(store)
	assert _schedules(store) == []


def test_accepting_twice_makes_one_schedule(store):
	_draft()
	first = _accept(store)
	asyncio.run(schedule_drafts.OPERATION.run(first))  # the outcome was lost
	[made] = _schedules(store)
	assert made.id == first.id and made.revision == 1


@pytest.mark.parametrize('landed, state', [(True, 'succeeded'), (False, 'failed')])
def test_one_cut_off_is_settled_by_reading_it_back(store, landed, state):
	_draft()
	action = _decide(store)
	with store.transaction() as conn:
		actions.move(conn, action, 'running')
	if landed:
		asyncio.run(schedule_drafts.OPERATION.run(actions.get(store, action)))
	_restarted(store)
	assert actions.get(store, action).state == state and len(_schedules(store)) == landed


# -- changing one --


def test_the_old_version_runs_until_a_change_is_accepted(store):
	_draft()
	_accept(store)
	_draft(name='morning MAIL', instruction='Only the bank.', at='08:00')
	pitches, found = _pitches(store)
	assert pitches[-1]['title'] == 'Change a schedule: Morning mail' and 'replaces' in found[-1]['state']['detail']
	[old] = _schedules(store)
	assert old.definition.instruction == 'Look at the mail.'
	assert _accept(store).state == 'succeeded'
	[new] = _schedules(store)
	assert (new.id, new.definition.name, new.definition.instruction, new.definition.timing.at) == (old.id, 'Morning mail', 'Only the bank.', '08:00')


def test_a_change_keeps_the_provider_and_says_what_happens_to_the_next_run(store, monkeypatch):
	_draft()
	_accept(store)
	monkeypatch.setattr(config, '_config', replace(config.get_config(), provider='codex'))
	_draft(instruction='Only the bank.')
	assert 'next run stays' in _pitches(store)[1][-1]['state']['detail']
	_accept(store)
	assert _schedules(store)[0].definition.provider == 'claude'
	_tool('set_schedule', {'name': 'Morning mail', 'state': 'paused'})
	_draft(instruction='Only the bank, again.')
	assert 'stays paused' in _pitches(store)[1][-1]['state']['detail']
	_draft(name='Another')
	_accept(store)
	assert [s.definition.provider for s in _schedules(store)] == ['codex', 'claude']


def _change(store):
	with store.transaction() as conn:
		[schedule] = schedules.listed(conn)
		schedules.accept(conn, 'x', replace(schedule.definition, instruction='Changed elsewhere.'), 0.0)


def _delete(store):
	_tool('set_schedule', {'name': 'Morning mail', 'state': 'deleted'})


@pytest.mark.parametrize('meanwhile, left, why', [(_change, ['Changed elsewhere.'], 'changed'), (_delete, [], 'deleted')])
def test_a_change_to_something_else_by_now_is_refused(store, meanwhile, left, why):
	_draft()
	_accept(store)
	_draft(instruction='Only the bank.')
	meanwhile(store)
	refused = _accept(store)
	assert refused.state == 'failed' and why in refused.outcome
	assert [s.definition.instruction for s in _schedules(store)] == left
	assert _accept(store).state == 'failed'  # nor does trying again bring it in


def test_a_new_schedule_never_replaces_one_that_took_its_name(store):
	_draft()
	with store.transaction() as conn:
		schedules.accept(conn, 'x', schedules.Definition('MORNING mail', 'Mine.', 'Always.', 'claude', Every(60)), 0.0)
	refused = _accept(store)
	assert refused.state == 'failed' and 'now' in refused.outcome and _schedules(store)[0].definition.instruction == 'Mine.'


def test_running_or_pausing_it_does_not_make_a_change_stale(store):
	_draft(base=HOURLY)
	_accept(store)
	_draft(base=HOURLY, instruction='Only the bank.')
	with store.transaction() as conn:
		[schedule] = schedules.listed(conn)
		schedules.run_due(conn, schedule.id, schedule.next_run)
		schedules.set_state(conn, schedules.named(conn, 'Morning mail'), 'paused', 0.0)
	assert _accept(store).state == 'succeeded' and _schedules(store)[0].paused


def test_an_older_draft_gives_way_to_a_newer_one(store):
	_draft()
	_draft(name='MORNING MAIL', instruction='Newer.')
	assert [a['state']['state'] for a in _pitches(store)[1]] == ['superseded', 'proposed']
	_accept(store)
	assert _schedules(store)[0].definition.instruction == 'Newer.'


# -- where it was asked --


def test_a_new_version_joins_the_drafts_own_conversation(store):
	_draft()
	[pitch], _ = _pitches(store)
	store.add_turn(pitch['id'], 'user', 'An hour later.')
	assert 'this conversation' in _draft(pitch['id'], at='08:00')
	assert len(_pitches(store)[0]) == 1
	with store.transaction() as conn:
		note = actions_note(linked(conn, pitch['id']))
	assert '8:00 AM' in note and '7:00 AM' not in note  # the next model reads the one that waits


def test_the_chat_that_asked_hears_what_became_of_it(store):
	sid = store.new_session()
	_draft(sid)
	_decide(store, 'decline')
	with store.transaction() as conn:
		assert '- declined: Start the schedule Morning mail' in actions_note(linked(conn, sid))


def test_outside_agents_cannot_draft(store):
	assert "can't" in _draft(AGENT_SESSION) and _pitches(store) == ([], [])


@pytest.mark.parametrize('bad, why', [
	({'at': '7'}, 'HH:MM'), ({'at': ''}, 'every_minutes'), ({'every_minutes': 60}, 'not both'), ({'days': 'someday'}, 'weekdays'),
	({'time_zone': 'Mars/Base'}, 'Mars/Base'), ({'at': '', 'days': '', 'every_minutes': 5}, '15 minutes'),
	({'at': '', 'every_minutes': 60}, 'at'), ({'name': ' '}, 'name'), ({'name': 'x' * 81}, 'name'), ({'name': 5}, 'name'),
	({'instruction': 'x' * 16_001}, 'instruction'), ({'posts_when': ['a']}, 'posts_when'), ({'instruction': None}, 'instruction'),
	({'at': '', 'days': '', 'every_minutes': 'often'}, 'whole number'),
])
def test_a_bad_draft_is_explained_to_the_model(store, bad, why):
	said = _draft(**bad)
	assert isinstance(said, ToolFailure) and why in said and _pitches(store) == ([], [])


def test_days_and_zone_have_defaults(store, monkeypatch):
	monkeypatch.setenv('TZ', 'Europe/Oslo')
	_draft(days='', time_zone='')
	_accept(store)
	assert _schedules(store)[0].definition.timing == Daily('07:00', tuple(range(7)), 'Europe/Oslo')


@pytest.mark.parametrize('tz, link, zone', [
	(':Asia/Tokyo', '', 'Asia/Tokyo'), ('', '/usr/share/zoneinfo/Asia/Tokyo', 'Asia/Tokyo'), ('CST6CDT,M3', '/etc/plain', 'UTC'), ('', '', 'UTC'),
])
def test_the_servers_own_zone(monkeypatch, tz, link, zone):
	monkeypatch.setenv('TZ', tz)
	monkeypatch.setattr(schedule_drafts.os.path, 'realpath', lambda _: link)
	assert schedule_drafts.server_zone() == zone


# -- listing, pausing and deleting --


def test_the_list_says_how_each_one_is_doing(store):
	assert 'no schedules' in _tool('list_schedules', {})
	_draft()
	_accept(store)
	_draft(base=HOURLY, name='Lease')
	_accept(store)
	with store.transaction() as conn:
		lease = schedules.named(conn, 'lease')
		schedules.run_due(conn, lease.id, lease.next_run)
		job = jobs.find(conn, schedules.named(conn, 'lease').last_job_id)
		jobs.move(conn, job, 'running')
		jobs.move(conn, jobs.find(conn, job.id), 'failed', outcome='Claude returned an error.')
	_tool('set_schedule', {'name': 'morning mail', 'state': 'paused'})
	said = _tool('list_schedules', {})
	lease, mail = said.index('Lease'), said.index('Morning mail')
	assert lease < mail
	for words in ('Every hour', 'On. Next run', 'Look at the mail.', 'Only if it needs me.', 'failed. Claude returned an error.'):
		assert words in said[lease:mail]
	for words in ('Weekdays at 7:00 AM, America/Chicago', 'Paused', "hasn't run yet"):
		assert words in said[mail:]
	assert 'Next run' not in said[mail:]


@pytest.mark.parametrize('ended, said', [
	({'state': 'completed', 'outcome': 'Only promotions.', 'silent': 1}, 'stayed silent. Only promotions.'),
	({'state': 'completed', 'outcome': 'Rent is due.'}, 'posted in Inbox. Rent is due.'), ({'state': 'cancelled', 'silent': 1}, 'was cancelled'),
	({'state': 'paused', 'reason': 'Claude is signed out.'}, 'waiting. Claude is signed out.'), ({'state': 'queued'}, "hasn't finished"),
])
def test_how_the_last_run_ended(store, ended, said):
	_draft(base=HOURLY)
	_accept(store)
	with store.transaction() as conn:
		[schedule] = schedules.listed(conn)
		schedules.run_due(conn, schedule.id, schedule.next_run)
		for name, value in ended.items():
			conn.execute(f'UPDATE jobs SET {name} = ?', (value,))
	assert said in _tool('list_schedules', {})


def test_the_owners_chats_set_a_schedule_at_once(store):
	_draft()
	_accept(store)
	assert 'paused' in _tool('set_schedule', {'name': 'MORNING mail', 'state': 'paused'}) and _schedules(store)[0].paused
	assert 'next runs' in _tool('set_schedule', {'name': 'Morning mail', 'state': 'on'}) and not _schedules(store)[0].paused
	assert 'deleted' in _tool('set_schedule', {'name': 'Morning mail', 'state': 'deleted'}) and _schedules(store) == []
	for args in ({'name': 'Morning mail', 'state': 'on'}, {'name': 'Morning mail', 'state': 'deleted'}, {'name': 'x', 'state': 'off'}):
		assert isinstance(_tool('set_schedule', args), ToolFailure)


def test_everyone_else_asks_before_setting_one(store, monkeypatch):
	[spec] = [s for s in specs() if s.name == 'set_schedule']
	assert spec.needs_approval and not any(s.needs_approval for s in specs() if s.name in ('draft_schedule', 'list_schedules'))
	monkeypatch.setattr(config, '_config', replace(config.get_config(), mcp_token='x' * 32))
	_draft()
	_accept(store)

	async def asks():
		await Approvals(store).queue('mcp', 'set_schedule', 'Delete it', {'name': 'Morning mail', 'state': 'deleted'})
	asyncio.run(asks())
	assert len(_schedules(store)) == 1
	_change(store)  # so what it would delete isn't what the agent saw
	assert _accept(store).state == 'superseded' and len(_schedules(store)) == 1
	assert _accept(store).state == 'succeeded' and _schedules(store) == []


@pytest.mark.parametrize('state', ['deleted', 'paused'])
@pytest.mark.parametrize('landed', [True, False])
def test_setting_one_that_was_cut_off_is_settled_by_reading_it_back(store, monkeypatch, state, landed):
	monkeypatch.setattr(config, '_config', replace(config.get_config(), mcp_token='x' * 32))
	_draft()
	_accept(store)

	async def asks():
		await Approvals(store).queue('mcp', 'set_schedule', 'Set it', {'name': 'Morning mail', 'state': state})
	asyncio.run(asks())
	action = _decide(store)
	with store.transaction() as conn:
		actions.move(conn, action, 'running')
	if landed:
		_tool('set_schedule', {'name': 'Morning mail', 'state': state})
	_restarted(store)
	assert actions.get(store, action).state == ('succeeded' if landed else 'failed')


# -- on the Mac --


WIRE = json.loads((Path(__file__).parent / 'fixtures/direct/inbox.json').read_text())


def test_the_macs_commands_match_the_shared_fixture(store):
	"""The Swift tests read the same file."""
	with store.transaction() as conn:
		conn.execute("INSERT INTO sessions (id, started_at) VALUES ('s-1', 1.0)")
	for name in ('draft_schedule', 'set_schedule'):
		asked = WIRE[name]
		assert direct_gateway._answer(store, MAC, asked['send']) == asked['receive']
		assert direct_gateway._answer(store, MAC, asked['send']) == asked['receive']  # the acknowledgement was lost
		if name == 'draft_schedule':
			assert len(_pitches(store)[1]) == 1
			_accept(store)
	assert _schedules(store)[0].paused


@pytest.mark.parametrize('name, args', [
	('draft_schedule', {'session_id': 'gone', **DAILY}), ('draft_schedule', {'session_id': 's-1', **DAILY, 'at': 'noon'}),
	('set_schedule', {'name': 'Nothing', 'state': 'paused'}),
])
def test_what_the_mac_cannot_have_is_refused_in_words(store, name, args):
	with store.transaction() as conn:
		conn.execute("INSERT INTO sessions (id, started_at) VALUES ('s-1', 1.0)")
	with pytest.raises(DirectError) as refused:
		Commands(store).run(MAC, 'c1', name, args)
	assert str(refused.value) and refused.value.code in ('not_found', 'invalid') and _pitches(store) == ([], [])


def test_turning_tools_off_covers_schedules(store, monkeypatch):
	_draft()
	monkeypatch.setattr(config, '_config', replace(config.get_config(), tools_enabled=False))
	assert _accept(store).state == 'cancelled' and _schedules(store) == []
	with pytest.raises(DirectError):
		Commands(store).run(MAC, 'c1', 'set_schedule', {'name': 'Morning mail', 'state': 'paused'})


def test_a_turn_on_the_mac_can_read_the_list(store):
	ticket = DirectTurns(store).begin('', 'r1', 0, 'claude', 'What is scheduled?', MAC)
	asked = {'v': 2, 'type': 'library', 'turn_id': ticket.turn_id, 'tool': 'list_schedules', 'args': {}}
	assert 'no schedules' in direct_gateway._answer(store, MAC, asked)['text']
	assert direct_gateway._answer(store, MAC, asked | {'tool': 'set_schedule'})['code'] == 'invalid'


def test_a_check_that_drafts_one_is_heard_in_inbox(store):
	with store.transaction() as conn:
		job = jobs.check(conn, 'Look', 'claude', schedule_id=None)
	_draft(job)
	assert [a['summary'] for a in store.linked_actions(inbox.INBOX)] == ['Start the schedule Morning mail']
