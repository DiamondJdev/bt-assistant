import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic import ValidationError

from bt.transcript.commands import Command, CommandArgs, Commands
from bt.transcript.direct import DirectError
from bt.transcript.store import TranscriptStore


class Rename(CommandArgs):
	session_id: str
	label: str


def _rename(conn: sqlite3.Connection, profile_id: str, args: Rename) -> dict:
	if args.label == 'stale':
		raise DirectError('conflict', 'It changed.', 7)
	conn.execute("UPDATE sessions SET label = label || ? WHERE id = ?", (args.label, args.session_id))
	return {'label': conn.execute('SELECT label FROM sessions WHERE id = ?', (args.session_id,)).fetchone()[0]}


REGISTRY = {'rename': Command(Rename, _rename)}


@pytest.fixture
def store(tmp_path):
	db = TranscriptStore(str(tmp_path / 'bt.db'))
	yield db
	db.close()


@pytest.fixture
def commands(store):
	return Commands(store, REGISTRY)


def _label(store):
	return store.list_sessions()[0]['label']


def test_a_repeat_returns_the_first_receipt(store, commands):
	args = {'session_id': store.new_session('a'), 'label': 'b'}
	first = commands.run('mac', 'r1', 'rename', args)
	assert (first.request_id, first.name, first.result) == ('r1', 'rename', {'label': 'ab'})
	assert commands.run('mac', 'r1', 'rename', args) == first
	assert commands.receipt('mac', 'r1') == first
	assert _label(store) == 'ab'


def test_a_repeat_after_a_restart_returns_the_first_receipt(tmp_path):
	path = str(tmp_path / 'bt.db')
	store = TranscriptStore(path)
	args = {'session_id': store.new_session('a'), 'label': 'b'}
	first = Commands(store, REGISTRY).run('mac', 'r1', 'rename', args)
	store.close()
	store = TranscriptStore(path)
	assert Commands(store, REGISTRY).run('mac', 'r1', 'rename', args) == first
	assert _label(store) == 'ab'
	store.close()


def test_a_repeat_after_the_command_changed_returns_the_first_receipt(store, commands):
	args = {'session_id': store.new_session('a'), 'label': 'b'}
	first = commands.run('mac', 'r1', 'rename', args)
	assert Commands(store, {}).run('mac', 'r1', 'rename', args) == first


def test_changed_fields_conflict(store, commands):
	sid = store.new_session('a')
	commands.run('mac', 'r1', 'rename', {'session_id': sid, 'label': 'b'})
	with pytest.raises(DirectError) as caught:
		commands.run('mac', 'r1', 'rename', {'session_id': sid, 'label': 'c'})
	assert caught.value.code == 'conflict'
	assert _label(store) == 'ab'


def test_a_refusal_leaves_no_receipt(store, commands):
	sid = store.new_session('a')
	with pytest.raises(DirectError) as caught:
		commands.run('mac', 'r1', 'rename', {'session_id': sid, 'label': 'stale'})
	assert caught.value.revision == 7
	with pytest.raises(DirectError) as missing:
		commands.receipt('mac', 'r1')
	assert missing.value.code == 'not_found'
	assert commands.run('mac', 'r1', 'rename', {'session_id': sid, 'label': 'b'}).result == {'label': 'ab'}


def test_a_receipt_that_cannot_be_saved_undoes_the_change(store, commands):
	sid = store.new_session('a')
	store._conn.execute("CREATE TRIGGER stop BEFORE INSERT ON command_receipts BEGIN SELECT RAISE(ABORT, 'disk'); END")
	with pytest.raises(sqlite3.Error):
		commands.run('mac', 'r1', 'rename', {'session_id': sid, 'label': 'b'})
	assert _label(store) == 'a'


def test_profiles_do_not_share_request_ids(store, commands):
	args = {'session_id': store.new_session('a'), 'label': 'b'}
	commands.run('mac', 'r1', 'rename', args)
	with pytest.raises(DirectError):
		commands.receipt('other', 'r1')
	assert commands.run('other', 'r1', 'rename', args).result == {'label': 'abb'}


def test_concurrent_repeats_apply_once(store, commands):
	args = {'session_id': store.new_session('a'), 'label': 'b'}
	with ThreadPoolExecutor(8) as pool:
		receipts = list(pool.map(lambda _: commands.run('mac', 'r1', 'rename', args), range(8)))
	assert all(r == receipts[0] for r in receipts)
	assert _label(store) == 'ab'


def test_unknown_commands_and_fields_are_refused(store, commands):
	with pytest.raises(DirectError) as caught:
		commands.run('mac', 'r1', 'erase', {})
	assert caught.value.code == 'invalid'
	with pytest.raises(ValidationError):
		commands.run('mac', 'r1', 'rename', {'session_id': 's', 'label': 'b', 'force': True})
