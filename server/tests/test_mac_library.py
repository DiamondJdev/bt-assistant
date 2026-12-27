"""Memories and skills in turns the Mac runs: what comes with a ticket, what a turn may open, and saving."""

import json
import re
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from bt import library, skill_library
from bt.config import get_config
from bt.gateway import chat_ws, direct as direct_ws, gateway
from bt.library import MemoryStore
from bt.skill_library import SkillLibrary
from bt.personality import system_prompt
from bt.transcript import commands, memory_edits, store as store_mod
from bt.transcript.commands import Commands
from bt.transcript.direct import DirectError, DirectTurns
from bt.transcript.store import TranscriptStore

MAC = 'mac-dev'


@pytest.fixture
def store(tmp_path, monkeypatch):
    db = TranscriptStore(str(tmp_path / 'bt.db'))
    monkeypatch.setattr(store_mod, '_STORE', db)
    yield db
    db.close()


@pytest.fixture
def memory(tmp_path, monkeypatch):
    made = MemoryStore(tmp_path / 'memory')
    monkeypatch.setattr(library, '_MEMORY', made)
    made.write('coffee', 'Drinks coffee black.', 'No sugar.')
    made.write('desk', 'Works at a standing desk.', 'Oak.')
    return made


@pytest.fixture(autouse=True)
def skills(tmp_path, monkeypatch):
    made = SkillLibrary(tmp_path / 'skills')
    monkeypatch.setattr(skill_library, '_SKILLS', made)
    made.install('lab-report', 'Formats lab reports.', 'First, the title.')
    return made


@pytest.fixture
def client(store, memory, monkeypatch):
    monkeypatch.setattr(gateway, 'store', store)
    monkeypatch.setattr(chat_ws, 'store', store)
    with TestClient(gateway.app, base_url='https://testserver') as made:
        yield made


@pytest.fixture
def ws(client):
    with client.websocket_connect('/runtime/v1/ws') as ws:
        assert _ask(ws, 'hello', profile_id=MAC)['type'] == 'ready'
        yield ws


def _ask(ws, kind, **fields):
    ws.send_json({'v': 2, 'type': kind, **fields})
    return ws.receive_json()


def _begin(ws, text='How do I take my coffee?', request='r1', session='', revision=0):
    return _ask(ws, 'begin', session_id=session, branch_id='main', request_id=request, revision=revision, provider='claude', text=text)


def _finish(ws, ticket, ref='native-1'):
    return _ask(ws, 'finish', turn_id=ticket['turn_id'], revision=ticket['revision'], status='completed', text='ok', native_ref=ref)


def _open(ws, ticket, tool, **args):
    return _ask(ws, 'library', turn_id=ticket['turn_id'], tool=tool, args=args)


def _save(store, request='s1', **changed):
    args = {'name': 'Tea Order', 'description': 'Drinks tea.', 'body': 'Green.', **changed}
    return Commands(store).run(MAC, request, 'save_memory', args).result


# -- what comes with a ticket --


def test_a_ticket_brings_what_matches_and_apart_from_it_the_titles(ws):
    first = _begin(ws)
    assert 'Drinks coffee black. No sugar.' in first['library'] and 'lab-report' in first['library']
    assert 'desk' not in first['library'] and 'desk: Works at a standing desk.' in first['titles'] and 'Oak' not in first['titles']
    # A lost ticket is asked for again, and it has to say the same.
    repeated = _ask(ws, 'status', request_id='r1')['ticket']
    assert (repeated['library'], repeated['titles']) == (first['library'], first['titles'])
    done = _finish(ws, first)
    ended = _ask(ws, 'status', request_id='r1')['ticket']
    assert (ended['library'], ended['titles']) == (None, None)
    again = _begin(ws, 'Format my lab reports', 'r2', first['session_id'], done['revision'])
    assert again['resume_ref'] == 'native-1'
    assert 'lab-report: Formats lab reports.' in again['library'] and 'desk' not in again['library']
    assert 'desk' in again['titles']  # for the app, if that session turns out to be lost


def test_a_short_answer_is_matched_with_the_message_before_it(ws):
    first = _begin(ws)
    again = _begin(ws, 'Yes.', 'r2', first['session_id'], _finish(ws, first)['revision'])
    assert 'No sugar.' in again['library']


def test_what_comes_with_a_ticket_has_a_limit(ws, memory):
    for n in range(40):
        memory.write(f'note-{n}', 'x' * 1_000, '')
    ticket = _begin(ws)
    assert len(ticket['library'] + ticket['titles']) <= direct_ws.MAX_LIBRARY_CHARS and 'No sugar.' in ticket['library']
    # Whole titles only, and it says that there are more.
    assert ticket['titles'].endswith('x More memories exist. Use memory_search to find them.')
    assert all(len(run) == 1_000 for run in re.findall('x{2,}', ticket['titles']))


def test_a_library_that_cannot_be_read_never_costs_the_message(ws, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError('no')
    monkeypatch.setattr(direct_ws, 'library_note', broken)
    ticket = _begin(ws)
    assert ticket['type'] == 'ticket' and ticket['library'] is None and ticket['titles'] is None


# -- what a running turn may open --


def test_a_running_turn_opens_memories_and_skills(ws):
    ticket = _begin(ws)
    assert _open(ws, ticket, 'memory_search', query='coffee')['text'].startswith('Matching memories.')
    assert _open(ws, ticket, 'memory_read', name='desk')['text'] == 'Works at a standing desk. Oak.'
    skill = _open(ws, ticket, 'load_skill', name='lab-report')
    assert skill['type'] == 'read' and 'First, the title.' in skill['text'] and 'adds no tools' in skill['text']


@pytest.mark.parametrize('tool, args, said', [
    ('memory_search', {}, 'requires query'), ('load_skill', {'name': 'nothing'}, 'no skill named nothing'),
    ('memory_read', {'name': 'nothing'}, 'no memory named nothing'),
    ('load_skill', {'name': 'lab-report', 'file': 'nothing.md'}, 'nothing.md'),
])
def test_what_could_not_be_opened_is_refused_so_the_app_shows_it_failed(ws, tool, args, said):
    refusal = _open(ws, _begin(ws), tool, **args)
    assert (refusal['type'], refusal['code']) == ('error', 'invalid') and said in refusal['message']


@pytest.mark.parametrize('tool', ['memory_write', 'draft_skill', 'environment_report', ''])
def test_nothing_else_can_be_run_this_way(ws, memory, tool):
    before = memory.index()
    args = {'name': 'x', 'description': 'x', 'body': 'x'}
    assert _open(ws, _begin(ws), tool, **args)['code'] == 'invalid'
    assert memory.index() == before


def test_only_the_turns_own_app_may_open_it_and_only_while_it_runs(ws, client):
    ticket = _begin(ws)
    with client.websocket_connect('/runtime/v1/ws') as other:
        _ask(other, 'hello', profile_id='other-mac')
        assert _open(other, ticket, 'memory_search', query='coffee')['code'] == 'conflict'
    _finish(ws, ticket)
    assert _open(ws, ticket, 'memory_search', query='coffee')['code'] == 'conflict'


def test_turning_tools_off_covers_the_mac(ws, store, monkeypatch):
    off = replace(get_config(), tools_enabled=False)
    for module in (direct_ws, commands):
        monkeypatch.setattr(module, 'get_config', lambda: off)
    monkeypatch.setattr(system_prompt, 'CONFIG', off)
    ticket = _begin(ws)
    assert 'turned off' in ticket['library'] and 'lab-report' not in ticket['library']
    assert _open(ws, ticket, 'memory_search', query='coffee')['code'] == 'invalid'
    with pytest.raises(DirectError):
        _save(store)


# -- saving --


def test_a_memory_is_saved_once(store, memory):
    assert _save(store) == {'memory_id': 'tea-order'}
    assert (memory.read('tea-order').description, memory.read('tea-order').type) == ('Drinks tea.', 'user')
    assert 'tea-order' in (memory._root / 'MEMORY.md').read_text()
    memory.write('tea-order', 'Quit tea.', '')
    _save(store)
    assert memory.read('tea-order').description == 'Quit tea.'


def test_the_first_memory_makes_the_folder(store, tmp_path, monkeypatch):
    made = MemoryStore(tmp_path / 'new' / 'memory')
    monkeypatch.setattr(library, '_MEMORY', made)
    _save(store)
    assert made.read('tea-order').body == 'Green.'


def test_saving_under_a_name_replaces_the_old_fact(store, memory):
    _save(store, name='coffee', description='Quit coffee.', body='', type='feedback')
    assert memory.read('coffee').type == 'feedback'
    assert 'black' not in library.recall(memory.search('coffee'))


@pytest.mark.parametrize('bad', [{'name': '../..'}, {'description': ' '}, {'type': 'secret'}, {'extra': 1}])
def test_a_memory_that_cannot_be_saved_leaves_nothing(store, memory, bad):
    before = memory.index()
    with pytest.raises(Exception):
        _save(store, **bad)
    assert memory.index() == before
    with pytest.raises(DirectError):
        Commands(store).receipt(MAC, 's1')


@pytest.mark.parametrize('long', [{'name': 'n' * 201}, {'description': 'd' * 2_001}, {'body': 'b' * 100_001}])
def test_a_memory_that_is_too_long_is_refused_with_the_limits(store, long):
    with pytest.raises(DirectError, match='2,000 for the description') as caught:
        _save(store, **long)
    assert caught.value.code == 'invalid'


def test_a_save_that_could_not_be_written_is_finished_at_the_next_start(store, memory, monkeypatch):
    def full(*args):
        raise OSError('disk full')
    with monkeypatch.context() as broken:
        broken.setattr(library, 'write_atomic', full)
        with pytest.raises(DirectError) as caught:
            _save(store)
        assert caught.value.code == 'failed' and memory.read('tea-order') is None
    memory_edits.recover(store)
    assert memory.read('tea-order').description == 'Drinks tea.'


# -- the owner's edits --


@pytest.mark.parametrize('open_during_edit', [False, True])
def test_a_mac_session_that_may_hold_old_words_is_not_resumed(store, memory, open_during_edit):
    turns = DirectTurns(store)
    ticket = turns.begin('', 'r1', 0, 'claude', 'coffee?', MAC)
    done = (ticket.turn_id, ticket.revision, 'completed', 'black', 'native-1')
    if not open_during_edit:
        turns.finish(*done)
    seen = memory.find('coffee')
    args = {'memory_id': 'coffee', 'revision': seen.revision, 'description': 'Drinks tea.', 'body': ''}
    Commands(store).run(MAC, 'c1', 'correct_memory', args)
    receipt = turns.finish(*done)  # a repeat still gets its receipt
    sid = ticket.session_id
    assert turns.status(MAC, session_id=sid).resume_refs == {}
    after = turns.begin(sid, 'r2', receipt.revision, 'claude', 'and now?', MAC)
    assert (after.resume_ref, after.seen_revision, len(after.history)) == (None, 0, 3)
    receipt = turns.finish(after.turn_id, after.revision, 'completed', 'tea', 'native-2')
    assert turns.begin(sid, 'r3', receipt.revision, 'claude', 'again', MAC).resume_ref == 'native-2'


def test_a_session_from_before_an_edit_reached_its_file_is_not_resumed(store, memory, monkeypatch):
    def full(*args):
        raise OSError('disk full')
    turns = DirectTurns(store)
    args = {'memory_id': 'coffee', 'revision': memory.find('coffee').revision, 'description': 'Drinks tea.', 'body': ''}
    with monkeypatch.context() as broken:
        broken.setattr(library, 'write_atomic', full)
        with pytest.raises(DirectError):
            Commands(store).run(MAC, 'c1', 'correct_memory', args)
    ticket = turns.begin('', 'r1', 0, 'claude', 'coffee?', MAC)  # the file still has the old words
    receipt = turns.finish(ticket.turn_id, ticket.revision, 'completed', 'black', 'native-1')
    memory_edits.recover(store)
    assert turns.begin(ticket.session_id, 'r2', receipt.revision, 'claude', 'and now?', MAC).resume_ref is None


def test_what_bt_saves_does_not_retire_a_session(store, memory):
    seen = memory.find('coffee')
    Commands(store).run(MAC, 'c1', 'correct_memory', {'memory_id': 'coffee', 'revision': seen.revision, 'description': 'Tea.', 'body': ''})
    turns = DirectTurns(store)
    ticket = turns.begin('', 'r1', 0, 'claude', 'Hi', MAC)
    _save(store, name='coffee')
    receipt = turns.finish(ticket.turn_id, ticket.revision, 'completed', 'ok', 'native-1')
    assert turns.begin(ticket.session_id, 'r2', receipt.revision, 'claude', 'Again', MAC).resume_ref == 'native-1'
