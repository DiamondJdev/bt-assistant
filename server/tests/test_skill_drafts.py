import asyncio

import pytest

from bt import skill_library
from bt.approvals import AGENT_SESSION, Approvals
from bt.skill_library import SkillLibrary
from bt.tools import builtin
from bt.tools.registry import ToolContext
from bt.transcript import actions, changes
from bt.transcript.commands import Commands
from bt.transcript.store import TranscriptStore

DRAFT = {'name': 'lab-report', 'description': 'Formats lab reports: CHEM.', 'body': 'First, the title.\n\nThen the data.'}


@pytest.fixture
def path(tmp_path):
	return str(tmp_path / 'bt.db')


@pytest.fixture
def store(path, monkeypatch):
	db = TranscriptStore(path)
	monkeypatch.setattr('bt.transcript.store._STORE', db)
	yield db
	db.close()


@pytest.fixture
def skills(tmp_path, monkeypatch):
	made = SkillLibrary(tmp_path / 'skills')
	monkeypatch.setattr(skill_library, '_SKILLS', made)
	return made


def _draft(skills, session='s1', **changed):
	return asyncio.run(builtin.draft_skill(ToolContext(session, None, skills, 'text'), **{**DRAFT, **changed}))


def _pitches(store):
	with store.transaction() as conn:
		entries = changes.page(conn, '', 0).entries
	return [e['state'] for e in entries if e['kind'] == 'pitch'], [e for e in entries if e['kind'] == 'action']


def _decide(store, verdict, request='d1'):
	action = _pitches(store)[1][-1]
	Commands(store).run('mac', request, 'decide', {
		'decision': verdict, 'actions': [{'action_id': action['id'], 'revision': action['revision']}],
	})


def _restarted(store):
	async def go():
		queue = Approvals(store)
		queue.start()
		await queue.actions.idle()
		await queue.stop()
	asyncio.run(go())


def test_a_draft_is_inactive_until_the_owner_accepts_it(store, skills):
	assert 'Inbox' in _draft(skills)
	[pitch], [action] = _pitches(store)
	assert action['state']['state'] == 'proposed' and pitch['provider'] == 'bt'
	# The owner accepts what they read, so all of it is there.
	assert all(DRAFT[part] in pitch['text'] for part in DRAFT)
	_restarted(store)
	assert skills.get('lab-report') is None and not skills.root.exists()
	_decide(store, 'approve')
	_restarted(store)
	assert _pitches(store)[1][0]['state']['state'] == 'succeeded'
	found = skills.get('lab-report')
	assert (found.description, found.body, found.imported) == (DRAFT['description'], DRAFT['body'], True)


def test_a_declined_draft_never_lands(store, skills):
	_draft(skills)
	_decide(store, 'decline')
	_restarted(store)
	assert skills.get('lab-report') is None


def test_a_draft_does_not_replace_a_skill_that_changed_since(store, skills):
	skills.install('lab-report', 'Old.', 'Old.')
	_draft(skills)
	assert 'replaces' in _pitches(store)[0][0]['text']
	skills.install('lab-report', 'Synced.', 'Synced.')
	_decide(store, 'approve')
	_restarted(store)
	assert skills.get('lab-report').body == 'Synced.'
	assert [a['state']['state'] for a in _pitches(store)[1]] == ['superseded', 'proposed']


def test_a_new_skill_never_replaces_one_that_appeared_since(store, skills):
	_draft(skills)
	assert 'replaces' not in _pitches(store)[0][0]['text']
	skills.install('lab-report', 'Mine.', 'Mine.')
	_decide(store, 'approve')
	_restarted(store)
	assert skills.get('lab-report').body == 'Mine.'
	[action] = _pitches(store)[1]
	assert action['state']['state'] == 'failed' and 'now' in actions.get(store, action['id']).outcome


def test_a_new_version_keeps_where_the_skill_is_used(store, skills):
	(skills.root / 'lab-report').mkdir(parents=True)
	(skills.root / 'lab-report' / 'SKILL.md').write_text('---\ndescription: Old.\nsurfaces: text\n---\n\nOld.\n')
	_draft(skills)
	assert 'text chats only' in _pitches(store)[0][0]['text']
	_decide(store, 'approve')
	_restarted(store)
	found = skills.get('lab-report')
	assert found.body == DRAFT['body'] and found.surfaces == {'text'}


@pytest.mark.parametrize('landed, state', [(True, 'succeeded'), (False, 'failed')])
def test_an_install_cut_off_is_settled_by_reading_it_back(store, skills, landed, state):
	_draft(skills)
	_decide(store, 'approve')
	action = _pitches(store)[1][0]['id']
	with store.transaction() as conn:
		actions.move(conn, action, 'running')
	if landed:
		skills.install(**DRAFT)
	_restarted(store)
	assert actions.get(store, action).state == state


@pytest.mark.parametrize('bad', [
	{'name': '../escape'}, {'name': 'Bad Name'}, {'name': 'network-triage'}, {'description': ' '}, {'description': 'x' * 2000},
	{'body': ' '}, {'body': 'x' * 50_000}, {'name': 5}, {'body': None},
])
def test_a_bad_draft_is_refused_before_the_owner_sees_it(store, skills, bad):
	with pytest.raises(ValueError):
		_draft(skills, **bad)
	assert _pitches(store) == ([], [])


def test_outside_agents_cannot_draft(store, skills):
	assert "can't" in _draft(skills, session=AGENT_SESSION)
	assert _pitches(store) == ([], [])


def test_an_install_does_not_follow_a_link(store, skills, tmp_path):
	_draft(skills)
	outside = tmp_path / 'outside'
	outside.mkdir()
	skills.root.mkdir()
	(skills.root / 'lab-report').symlink_to(outside)
	_decide(store, 'approve')
	_restarted(store)
	assert list(outside.iterdir()) == [] and actions.get(store, _pitches(store)[1][0]['id']).state != 'succeeded'
