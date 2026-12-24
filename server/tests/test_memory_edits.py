import json
import os
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bt import library, skill_library
from bt.gateway import gateway
from bt.library import MemoryStore
from bt.personality import system_prompt
from bt.skill_library import SkillLibrary
from bt.transcript import memory_edits
from bt.transcript.commands import Commands
from bt.transcript.direct import DirectError
from bt.transcript.store import TranscriptStore

MAC = 'mac-dev'
WIRE = json.loads((Path(__file__).parent / 'fixtures/direct/library.json').read_text())


@pytest.fixture
def path(tmp_path):
	return str(tmp_path / 'bt.db')


@pytest.fixture
def store(path):
	db = TranscriptStore(path)
	yield db
	db.close()


@pytest.fixture
def memory(tmp_path, monkeypatch):
	made = MemoryStore(tmp_path / 'memory')
	monkeypatch.setattr(library, '_MEMORY', made)
	made.write('coffee', 'Drinks coffee black.', 'No sugar.')
	return made


def _entry(memory, file_id='coffee'):
	return next(m for m in memory.index() if m.id == file_id)


def _correct(memory, file_id='coffee', **changed):
	seen = _entry(memory, file_id)
	return {'memory_id': file_id, 'revision': seen.revision, 'description': 'Drinks tea.', 'body': 'Green.', **changed}


def _run(store, name, args, request='r1'):
	return Commands(store).run(MAC, request, name, args).result


def _waiting(store):
	return store._conn.execute('SELECT COUNT(*) FROM memory_edits').fetchone()[0]


# -- correcting and deleting --


def test_a_correction_leaves_active_recall_at_once(store, memory):
	system_prompt.render_system_prompt()  # fills the cache
	_run(store, 'correct_memory', _correct(memory))
	assert 'black' not in library.recall(memory.search('coffee black sugar'))
	assert 'black' not in system_prompt.turn_note('how do I take my coffee')
	prompt = system_prompt.render_system_prompt()
	assert 'coffee: Drinks tea.' in prompt and 'black' not in prompt
	assert 'black' not in (memory._root / 'MEMORY.md').read_text()
	kept = memory.read('coffee')
	assert (kept.name, kept.type, kept.description, kept.body) == ('coffee', 'user', 'Drinks tea.', 'Green.')


def test_a_deleted_memory_leaves_active_recall_at_once(store, memory):
	seen = _entry(memory)
	_run(store, 'delete_memory', {'memory_id': 'coffee', 'revision': seen.revision})
	assert memory.index() == [] and memory.search('coffee') == [] and memory.read('coffee') is None
	assert 'coffee' not in (memory._root / 'MEMORY.md').read_text()
	assert 'coffee' not in system_prompt.render_system_prompt()
	assert _waiting(store) == 0  # its words aren't kept anywhere


def test_a_stale_edit_is_refused_and_changes_nothing(store, memory):
	stale = _correct(memory)
	memory.write('coffee', 'Quit coffee.', '')
	for name, args in (('correct_memory', stale), ('delete_memory', {'memory_id': 'coffee', 'revision': stale['revision']})):
		with pytest.raises(DirectError) as caught:
			_run(store, name, args)
		assert caught.value.code == 'conflict'
	assert memory.read('coffee').description == 'Quit coffee.'
	with pytest.raises(DirectError):
		Commands(store).receipt(MAC, 'r1')


def test_an_edit_made_by_hand_counts_as_a_change(store, memory):
	stale = _correct(memory)
	file = memory._root / 'coffee.md'
	file.write_text(file.read_text().replace('black', 'white'))
	with pytest.raises(DirectError):
		_run(store, 'correct_memory', stale)


def test_a_repeat_does_nothing_twice(store, memory):
	args = _correct(memory)
	first = _run(store, 'correct_memory', args)
	memory.write('coffee', 'Changed later.', '')
	assert _run(store, 'correct_memory', args) == first
	assert memory.read('coffee').description == 'Changed later.'
	with pytest.raises(DirectError) as caught:
		_run(store, 'correct_memory', {**args, 'body': 'other'})
	assert caught.value.code == 'conflict'


def test_a_repeated_delete_spares_a_memory_written_since(store, memory):
	args = {'memory_id': 'coffee', 'revision': _entry(memory).revision}
	first = _run(store, 'delete_memory', args)
	memory.write('coffee', 'Drinks coffee black.', 'No sugar.')  # just as it was
	assert _run(store, 'delete_memory', args) == first
	assert memory.read('coffee') is not None


@pytest.mark.parametrize('bad', ['../coffee', '/etc/passwd', 'MEMORY', '..', '', 'coffee.md', 'nope'])
def test_only_a_listed_memory_can_be_named(store, memory, bad):
	outside = memory._root.parent / 'coffee.md'
	outside.write_text('---\ndescription: Not yours.\n---\n')
	with pytest.raises(Exception) as caught:
		_run(store, 'delete_memory', {'memory_id': bad, 'revision': _entry(memory).revision})
	assert getattr(caught.value, 'code', 'invalid') in ('not_found', 'invalid')
	assert outside.exists() and memory.read('coffee') is not None


def test_a_file_whose_name_is_not_a_slug_can_be_edited(store, memory):
	(memory._root / 'My Note.md').write_text('---\nname: Something else\ndescription: By hand.\ntype: project\n---\n\nbody\n')
	_run(store, 'correct_memory', _correct(memory, 'My Note'))
	found = _entry(memory, 'My Note')
	assert (found.name, found.type, found.description) == ('Something else', 'project', 'Drinks tea.')
	assert sorted(p.name for p in memory._root.glob('*.md')) == ['MEMORY.md', 'My Note.md', 'coffee.md']


@pytest.mark.parametrize('text', ['"Quoted" and "quoted"', 'a: b', "'x'", 'two\nlines'])
def test_a_correction_reads_back_as_written(store, memory, text):
	_run(store, 'correct_memory', _correct(memory, description=text))
	assert memory.read('coffee').description == ' '.join(text.split())


def test_an_empty_description_is_refused(store, memory):
	with pytest.raises(ValueError):
		_run(store, 'correct_memory', _correct(memory, description='  '))
	assert memory.read('coffee').description == 'Drinks coffee black.'


# -- crashes between the receipt and the file --


def _crash_before_the_file(store, memory, monkeypatch, name, args):
	"""The receipt is saved, and BT dies before it touches the file."""
	class Died(BaseException):
		pass

	def die(*_):
		raise Died

	with monkeypatch.context() as patch:
		patch.setattr(memory, 'swap', die)
		with pytest.raises(Died):
			_run(store, name, args)


@pytest.mark.parametrize('name', ['correct_memory', 'delete_memory'])
def test_a_crash_after_the_receipt_is_finished_at_the_next_start(path, memory, monkeypatch, name):
	store = TranscriptStore(path)
	args = _correct(memory) if name == 'correct_memory' else {'memory_id': 'coffee', 'revision': _entry(memory).revision}
	_crash_before_the_file(store, memory, monkeypatch, name, args)
	assert memory.read('coffee').description == 'Drinks coffee black.'
	store.close()

	store = TranscriptStore(path)
	memory_edits.recover(store)
	found = memory.read('coffee')
	assert found is None if name == 'delete_memory' else found.description == 'Drinks tea.'
	assert Commands(store).receipt(MAC, 'r1').result == {'memory_id': 'coffee'}
	assert _waiting(store) == 0
	store.close()


def test_a_crash_after_the_file_is_not_repeated(path, memory, monkeypatch):
	store = TranscriptStore(path)
	args = _correct(memory)
	_crash_before_the_file(store, memory, monkeypatch, 'correct_memory', args)
	[(content, base)] = store._conn.execute('SELECT content, base FROM memory_edits').fetchall()
	memory.swap('coffee', base, content)
	(memory._root / 'MEMORY.md').write_text('old')
	written = (memory._root / 'coffee.md').stat().st_mtime_ns
	store.close()
	store = TranscriptStore(path)
	memory_edits.recover(store)
	assert _waiting(store) == 0 and (memory._root / 'coffee.md').stat().st_mtime_ns == written
	assert 'Drinks tea.' in (memory._root / 'MEMORY.md').read_text()
	store.close()


def test_recovery_leaves_a_file_that_changed_meanwhile(store, memory, monkeypatch):
	_crash_before_the_file(store, memory, monkeypatch, 'delete_memory', {'memory_id': 'coffee', 'revision': _entry(memory).revision})
	memory.write('coffee', 'Newer.', '')
	memory_edits.recover(store)
	assert memory.read('coffee').description == 'Newer.' and _waiting(store) == 0


def test_a_crash_before_the_receipt_changes_nothing(store, memory):
	store._conn.execute("CREATE TRIGGER stop BEFORE INSERT ON command_receipts BEGIN SELECT RAISE(ABORT, 'disk'); END")
	with pytest.raises(Exception):
		_run(store, 'correct_memory', _correct(memory))
	assert memory.read('coffee').description == 'Drinks coffee black.' and _waiting(store) == 0


def test_a_folder_that_cannot_be_written_keeps_the_edit_and_says_so(store, memory):
	args = _correct(memory)
	os.chmod(memory._root, 0o500)
	try:
		with pytest.raises(DirectError) as caught:
			_run(store, 'correct_memory', args)
		assert caught.value.code == 'failed' and 'try again' in str(caught.value)
		memory_edits.recover(store)  # starting BT must not fail on it
	finally:
		os.chmod(memory._root, 0o700)
	assert _run(store, 'correct_memory', args) == {'memory_id': 'coffee'}  # the repeat finishes it
	assert memory.read('coffee').description == 'Drinks tea.' and _waiting(store) == 0


def _fail_for(memory, monkeypatch, stuck):
	swap = memory.swap

	def flaky(memory_id, base, content):
		if memory_id == stuck:
			raise PermissionError
		return swap(memory_id, base, content)

	monkeypatch.setattr(memory, 'swap', flaky)


def test_a_receipt_is_not_given_for_an_edit_that_is_still_waiting(store, memory, monkeypatch):
	args = _correct(memory)
	with monkeypatch.context() as patch:
		_fail_for(memory, patch, 'coffee')
		for ask in (lambda: _run(store, 'correct_memory', args), lambda: Commands(store).receipt(MAC, 'r1')):
			with pytest.raises(DirectError) as caught:
				ask()
			assert caught.value.code == 'failed'
		with pytest.raises(DirectError):  # a second edit would be based on words the file doesn't have yet
			_run(store, 'delete_memory', {'memory_id': 'coffee', 'revision': args['revision']}, 'r2')
	assert Commands(store).receipt(MAC, 'r1').result == {'memory_id': 'coffee'}
	assert memory.read('coffee').description == 'Drinks tea.' and _waiting(store) == 0


def test_one_stuck_memory_does_not_hold_up_the_others(store, memory, monkeypatch):
	memory.write('car', 'Drives a van.', '')
	_fail_for(memory, monkeypatch, 'coffee')
	with pytest.raises(DirectError):
		_run(store, 'correct_memory', _correct(memory))
	_run(store, 'correct_memory', _correct(memory, 'car'), 'r2')
	assert memory.read('car').description == 'Drinks tea.' and _waiting(store) == 1


def test_a_correction_keeps_the_rest_of_the_header(store, memory):
	file = memory._root / 'health.md'
	file.write_text('---\nsource: doctor visit\ndescription: Alergic to nuts.\ntags:\n  - health\n---\n\nx\n')
	_run(store, 'correct_memory', _correct(memory, 'health', description='Allergic to nuts.'))
	text = file.read_text()
	assert 'source: doctor visit\n' in text and 'tags:\n  - health\n' in text and 'Alergic' not in text
	assert _entry(memory, 'health').description == 'Allergic to nuts.' and _entry(memory, 'health').updated


def test_a_model_write_waits_for_an_edit_in_progress(store, memory):
	"""Otherwise the edit's receipt could name a change that never reached the file."""
	seen = []
	with memory_edits.settling(store):
		writer = threading.Thread(target=lambda: (memory.write('coffee', 'From the model.', ''), seen.append(1)))
		writer.start()
		writer.join(0.05)
		assert not seen
	writer.join(5)
	assert seen


# -- independence and robustness --


def test_removing_a_conversation_leaves_memories_alone(store, memory):
	"""BT can't delete conversations yet, so this removes one from the database directly."""
	sid = store.new_session('chat')
	store.add_turn(sid, 'user', 'I drink coffee black.')
	before = memory.index()
	with store.transaction() as conn:
		conn.execute('DELETE FROM turns WHERE session_id = ?', (sid,))
		conn.execute('DELETE FROM sessions WHERE id = ?', (sid,))
	assert memory.index() == before and memory.search('coffee')[0].name == 'coffee'


def test_a_file_that_is_not_text_does_not_break_recall(memory):
	(memory._root / 'bad.md').write_bytes(b'---\ndescription: \xff\n---\n')
	assert [m.name for m in memory.search('coffee')] == ['coffee']


def test_two_quick_writes_are_both_seen(memory):
	for n in range(50):
		memory.write('coffee', f'Fact {n:02}.', '')
		assert memory.index()[0].description == f'Fact {n:02}.'


@pytest.mark.parametrize('name', ['correct_memory', 'delete_memory'])
def test_the_app_and_the_server_agree_on_the_wire(monkeypatch, store, memory, tmp_path, name):
	"""The Swift tests read the same file."""
	(memory._root / 'coffee.md').write_text(
		'---\nname: coffee\ndescription: Drinks coffee black.\ntype: user\nupdated: "2026-12-19T18:05:00Z"\n---\n\nNo sugar.\nNo milk.\n'
	)
	skills = SkillLibrary(tmp_path / 'skills')
	skills.install('lab-report', 'Formats lab reports.', 'x')
	(skills.root / 'lab-report' / 'scripts').mkdir()
	(skills.root / 'empty').mkdir()
	monkeypatch.setattr(skill_library, '_SKILLS', skills)
	monkeypatch.setattr(gateway, 'store', TranscriptStore(':memory:'))
	with TestClient(gateway.app, base_url='https://testserver') as client:
		assert client.get('/library').json() == {**WIRE['library'], 'skills_folder': str(skills.root)}
	assert _run(store, name, WIRE[name]) == {'memory_id': 'coffee'}


def test_an_unreadable_folder_is_not_an_empty_one(monkeypatch, memory):
	monkeypatch.setattr(gateway, 'store', TranscriptStore(':memory:'))
	os.chmod(memory._root, 0)
	try:
		with TestClient(gateway.app, base_url='https://testserver') as client:
			assert client.get('/library').status_code == 503
	finally:
		os.chmod(memory._root, 0o700)


def test_bt_finishes_a_waiting_edit_when_it_starts(monkeypatch, path, memory):
	store = TranscriptStore(path)
	_crash_before_the_file(store, memory, monkeypatch, 'correct_memory', _correct(memory))
	monkeypatch.setattr(gateway, 'store', store)
	with TestClient(gateway.app, base_url='https://testserver'):
		pass
	assert memory.read('coffee').description == 'Drinks tea.'
