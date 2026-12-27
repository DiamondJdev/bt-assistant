import asyncio
import os
import threading

import pytest

from bt.approvals import AGENT_SESSION
from bt.tools import builtin
from bt.tools.registry import ToolContext
from bt.transcript import actions, jobs
from bt.transcript.commands import Commands
from bt.transcript.direct import DirectError
from test_skill_drafts import DRAFT, _decide, _draft, _note, _pitches, _restarted, path, skills, store  # noqa: F401 (fixtures)


def _ask(skills, name='lab-report', session='s1'):
	return asyncio.run(builtin.propose_skill_deletion(ToolContext(session, None, skills, 'text'), name))


def _states(store):
	return [a['state']['state'] for a in _pitches(store)[1]]


@pytest.fixture
def folder(skills):
	skills.install(**DRAFT)
	made = skills.root / 'lab-report'
	(made / 'scripts').mkdir()
	(made / 'scripts' / 'plot.py').write_text('print()')
	return made


def test_a_skill_stays_until_the_owner_accepts_its_deletion(store, skills, folder):
	assert 'Inbox' in _ask(skills)
	[pitch], [action] = _pitches(store)
	assert pitch['provider'] == 'bt' and action['state']['summary'] == 'Delete the skill lab-report'
	assert 'SKILL.md' in pitch['text'] and 'scripts/plot.py' in pitch['text']
	assert pitch['text'].endswith(action['state']['detail'])  # or the card would show the files twice
	_restarted(store)
	assert folder.exists()
	_decide(store, 'approve')
	_restarted(store)
	assert _states(store) == ['succeeded'] and list(skills.root.iterdir()) == []


def test_the_chat_that_asked_hears_what_became_of_it(store, skills, folder):
	sid = store.new_session()
	_ask(skills, session=sid)
	assert '- proposed: Delete the skill lab-report' in _note(store, sid)
	(folder / 'new.md').write_text('Synced.')
	_decide(store, 'approve')
	_restarted(store)
	_decide(store, 'approve', 'd2')  # the one BT asked again
	_restarted(store)
	assert '- succeeded: Delete the skill lab-report' in _note(store, sid)


def test_the_chat_a_job_came_from_hears_it_too(store, skills, folder):
	sid = store.new_session()
	turn = store.add_turn(sid, 'user', 'Clean up my skills').id
	with store.transaction() as conn:
		job = jobs.delegate(conn, sid, 'main', turn, 'Clean up', 'claude', None)['job_id']
	_ask(skills, session=job)
	assert 'Delete the skill lab-report' in _note(store, sid)


def test_a_declined_deletion_keeps_the_skill(store, skills, folder):
	_ask(skills)
	_decide(store, 'decline')
	_restarted(store)
	assert (folder / 'scripts' / 'plot.py').exists()


@pytest.mark.parametrize('file', ['SKILL.md', 'scripts/plot.py', 'new.md'])
def test_a_skill_that_changed_since_is_asked_about_again(store, skills, folder, file):
	_ask(skills)
	(folder / file).write_text('Synced.')
	_decide(store, 'approve')
	_restarted(store)
	assert folder.exists() and _states(store) == ['superseded', 'proposed']
	_decide(store, 'approve', 'd2')
	_restarted(store)
	assert not folder.exists() and _states(store) == ['superseded', 'succeeded']


def test_a_skill_already_gone_is_not_asked_about_again(store, skills, folder):
	_ask(skills)
	skills.remove('lab-report')
	_decide(store, 'approve')
	_restarted(store)
	assert _states(store) == ['succeeded']


@pytest.mark.parametrize('landed, state', [(True, 'succeeded'), (False, 'failed')])
def test_a_deletion_cut_off_is_settled_by_looking(store, skills, folder, landed, state):
	_ask(skills)
	_decide(store, 'approve')
	action = _pitches(store)[1][0]['id']
	with store.transaction() as conn:
		actions.move(conn, action, 'running')
	if landed:
		skills.remove('lab-report')
	_restarted(store)
	assert actions.get(store, action).state == state


@pytest.mark.parametrize('name', ['network-triage', 'missing', '', '.', '..', '../skills/lab-report', '.stfolder', 5])
def test_only_a_skill_of_the_owners_can_be_proposed(store, skills, folder, name):
	(skills.root / '.stfolder').mkdir()
	with pytest.raises(ValueError):
		_ask(skills, name)
	assert _pitches(store) == ([], [])


def test_a_linked_folder_is_refused_and_links_inside_are_not_followed(store, skills, folder, tmp_path):
	outside = tmp_path / 'outside'
	outside.mkdir()
	(outside / 'keep.md').write_text('Mine.')
	(skills.root / 'linked').symlink_to(outside)
	with pytest.raises(ValueError):
		_ask(skills, 'linked')
	(folder / 'notes').symlink_to(outside)
	_ask(skills)
	_decide(store, 'approve')
	_restarted(store)
	assert not folder.exists() and (outside / 'keep.md').read_text() == 'Mine.'


def test_a_broken_skill_can_be_deleted_too(store, skills):
	(skills.root / 'Old Notes').mkdir(parents=True)
	os.mkfifo(skills.root / 'Old Notes' / 'pipe')  # reading it would never end
	_ask(skills, 'Old Notes')
	_decide(store, 'approve')
	_restarted(store)
	assert _states(store) == ['succeeded'] and not (skills.root / 'Old Notes').exists()


def test_files_that_cannot_be_removed_are_mentioned(store, skills, folder, monkeypatch):
	def stuck(path):
		raise PermissionError(path)
	monkeypatch.setattr('bt.skill_library.shutil.rmtree', stuck)
	_ask(skills)
	_decide(store, 'approve')
	_restarted(store)
	[action] = _pitches(store)[1]
	assert action['state']['state'] == 'succeeded' and 'left' in action['state']['outcome'] and skills.get('lab-report') is None


def test_a_folder_that_cannot_be_read_is_refused_in_words(store, skills, folder):
	(folder / 'scripts').chmod(0)
	try:
		with pytest.raises(ValueError, match='read'):
			_ask(skills)
	finally:
		(folder / 'scripts').chmod(0o700)


def test_outside_agents_cannot_ask(store, skills, folder):
	assert "can't" in _ask(skills, session=AGENT_SESSION)
	assert _pitches(store) == ([], [])


def test_the_newest_request_replaces_the_waiting_one(store, skills, folder):
	_ask(skills)
	args = {'session_id': store.new_session(), 'name': 'lab-report'}
	first = Commands(store).run('mac', 'c1', 'propose_skill_deletion', args).result
	assert Commands(store).run('mac', 'c1', 'propose_skill_deletion', args).result == first
	assert 'Inbox' in first['message'] and _states(store) == ['superseded', 'proposed']


def test_it_joins_the_thread_of_a_pitch(store, skills, folder):
	_draft(skills, name='essay')
	[pitch], _ = _pitches(store)
	assert 'this conversation' in _ask(skills, session=pitch['id'])
	pitches, found = _pitches(store)
	assert len(pitches) == 1 and _states(store) == ['proposed', 'proposed'] and 'scripts/plot.py' in found[-1]['state']['detail']


@pytest.mark.parametrize('change', [{'name': 'missing'}, {'name': 'network-triage'}, {'session_id': 'gone'}])
def test_a_bad_request_from_the_mac_is_refused_in_words(store, skills, change):
	with pytest.raises(DirectError) as refused:
		Commands(store).run('mac', 'c1', 'propose_skill_deletion', {'session_id': store.new_session(), 'name': 'x', **change})
	assert str(refused.value) and _pitches(store) == ([], [])


def test_skill_folders_are_read_and_written_away_from_the_event_loop(store, skills, monkeypatch):
	threads = []
	for name in ('install', 'contents'):
		run = getattr(skills, name)
		monkeypatch.setattr(skills, name, lambda *args, run=run, **kwargs: threads.append(threading.current_thread()) or run(*args, **kwargs))
	_draft(skills, **DRAFT)
	_decide(store, 'approve')
	_restarted(store)
	_ask(skills)
	_decide(store, 'approve', 'd2')
	_restarted(store)
	assert not (skills.root / 'lab-report').exists()
	assert len(threads) > 2 and threading.main_thread() not in threads
