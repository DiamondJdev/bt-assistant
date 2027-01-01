import asyncio
import json
from pathlib import Path

import pytest

from bt import skill_library
from bt.approvals import AGENT_SESSION, Approvals
from bt.llm.handoff import actions_note
from bt.skill_library import SkillLibrary
from bt.tools import builtin
from bt.tools.registry import ToolContext
from bt.transcript import actions, changes, inbox
from bt.transcript.commands import Commands
from bt.transcript.direct import DirectError
from bt.transcript.inbox import INBOX
from bt.transcript.pitches import linked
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


# -- new versions --


def _reply(store, skills, pitch, by, **changed):
	"""The owner answers in the draft's thread, and BT drafts again: on the Mac through a command, elsewhere with its tool."""
	store.add_turn(pitch, 'user', 'Make it shorter.')
	if by == 'tool':
		return _draft(skills, session=pitch, **changed)
	args = {'session_id': pitch, **DRAFT, **changed}
	first = Commands(store).run('mac', 'c1', 'draft_skill', args).result
	assert Commands(store).run('mac', 'c1', 'draft_skill', args).result == first  # the acknowledgement was lost
	return first['message']


@pytest.mark.parametrize('by', ['tool', 'command'])
def test_asking_for_changes_puts_a_new_version_in_the_same_thread(store, skills, by):
	_draft(skills)
	[pitch], _ = _pitches(store)
	assert 'this conversation' in _reply(store, skills, pitch['id'], by, body='Shorter.')
	pitches, found = _pitches(store)
	assert [p['id'] for p in pitches] == [pitch['id']]
	assert [a['state']['state'] for a in found] == ['superseded', 'proposed']
	# The pitch still has the old words, so the new ones are on the action.
	assert 'Shorter.' in found[-1]['state']['detail'] and DRAFT['description'] in found[-1]['state']['detail']
	_decide(store, 'approve')
	_restarted(store)
	assert skills.get('lab-report').body == 'Shorter.'


def test_a_new_version_is_shown_in_inbox_before_a_typed_yes_can_approve_it(store, skills):
	_draft(skills)
	[pitch], _ = _pitches(store)
	[first] = store.history(INBOX)
	_reply(store, skills, pitch['id'], 'tool', body='Shorter.')
	shown = store.history(INBOX)
	assert len(shown) == 2 and 'Shorter.' in shown[1].text
	with store.transaction() as conn:
		[waiting] = inbox.open_requests(conn)
	assert waiting['turn_id'] == shown[1].id and first.ts < shown[1].ts <= waiting['asked_at']


def test_an_accepted_skill_can_be_changed_again_in_its_thread(store, skills):
	_draft(skills)
	[pitch], _ = _pitches(store)
	for number, body in enumerate(['Second.', 'Third.']):
		_decide(store, 'approve', f'd{number}')
		_restarted(store)
		_reply(store, skills, pitch['id'], 'tool', body=body)
	_decide(store, 'approve', 'last')
	_restarted(store)
	assert skills.get('lab-report').body == 'Third.'
	assert [a['state']['state'] for a in _pitches(store)[1]] == ['succeeded'] * 3


def test_another_skill_in_the_same_thread_leaves_the_first_waiting(store, skills):
	_draft(skills)
	[pitch], _ = _pitches(store)
	_reply(store, skills, pitch['id'], 'command', name='essay')
	assert [a['state']['state'] for a in _pitches(store)[1]] == ['proposed', 'proposed'] and len(_pitches(store)[0]) == 1


def test_a_new_version_from_another_chat_replaces_the_waiting_one(store, skills):
	_draft(skills)
	sid = store.new_session()
	assert 'Inbox' in Commands(store).run('mac', 'c1', 'draft_skill', {'session_id': sid, **DRAFT, 'body': 'Newer.'}).result['message']
	pitches, found = _pitches(store)
	assert len(pitches) == 2 and [a['state']['state'] for a in found] == ['superseded', 'proposed']


def test_a_failed_draft_cannot_be_tried_again_after_a_newer_one(store, skills):
	_draft(skills)
	[pitch], [first] = _pitches(store)
	with store.transaction() as conn:
		for state in ('approved', 'running', 'failed'):
			actions.move(conn, first['id'], state)
	_reply(store, skills, pitch['id'], 'tool', body='Shorter.')
	assert [a['state']['state'] for a in _pitches(store)[1]] == ['superseded', 'proposed']


def _note(store, pitch, readable=lambda _: True):
	with store.transaction() as conn:
		return actions_note(linked(conn, pitch, readable))


def test_the_chat_that_drafted_a_skill_hears_what_became_of_it(store, skills):
	sid = store.new_session()
	_draft(skills, session=sid)
	_decide(store, 'decline')
	assert '- declined: Add the skill lab-report' in _note(store, sid)


def test_the_next_model_reads_the_version_that_is_waiting(store, skills):
	_draft(skills)
	[pitch], _ = _pitches(store)
	assert 'Then the data' not in _note(store, pitch['id'])  # the conversation opens with it
	_reply(store, skills, pitch['id'], 'tool', body='Shorter.')
	note = _note(store, pitch['id'])
	assert 'Shorter.' in note and 'Then the data' not in note


def test_a_job_reads_the_newest_version_from_before_it_started(store, skills):
	_draft(skills)
	[pitch], _ = _pitches(store)
	_reply(store, skills, pitch['id'], 'tool', body='Second.')
	seen = {a['id'] for a in _pitches(store)[1]}
	_reply(store, skills, pitch['id'], 'tool', body='Third.')
	note = _note(store, pitch['id'], lambda action: action['id'] in seen)
	assert 'Second.' in note and 'Third.' not in note


@pytest.mark.parametrize('change', [{'name': '../escape'}, {'body': ' '}, {'session_id': 'gone'}])
def test_a_bad_draft_from_the_mac_is_refused_in_words(store, skills, change):
	with pytest.raises(DirectError) as refused:
		Commands(store).run('mac', 'c1', 'draft_skill', {'session_id': store.new_session(), **DRAFT, **change})
	assert str(refused.value) and _pitches(store) == ([], [])


def test_the_macs_command_matches_the_shared_fixture(store, skills):
	draft = json.loads((Path(__file__).parent / 'fixtures/direct/inbox.json').read_text())['draft']
	with store.transaction() as conn:
		conn.execute("INSERT INTO sessions (id, started_at) VALUES ('s-1', 1.0)")
	assert Commands(store).run('mac', 'cmd-1', 'draft_skill', draft['send']['args']).result == draft['receive']['result']
