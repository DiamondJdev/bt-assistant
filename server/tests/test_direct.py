import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from websockets.sync.client import connect

from bt.gateway import chat_ws, gateway
from bt.llm import claude_models
from bt.transcript import direct as direct_mod
from bt.transcript.commands import COMMANDS, Command, CommandArgs
from bt.transcript.direct import DirectError, DirectTurns
from bt.transcript.store import TranscriptStore

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/direct/v2.json').read_text())
MAC = 'mac-dev'


@pytest.fixture
def store(tmp_path):
    db = TranscriptStore(str(tmp_path / 'bt.db'))
    yield db
    db.close()


@pytest.fixture
def direct(store):
    return DirectTurns(store)


def _rows(store):
    return [store._conn.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0] for t in ('sessions', 'turns', 'direct_turns')]


def _refused(store, code, call, *args, **kwargs):
    before = _rows(store)
    with pytest.raises(DirectError) as caught:
        call(*args, **kwargs)
    assert caught.value.code == code
    assert _rows(store) == before
    return caught.value


def test_replay_after_restart(tmp_path):
    db_path = tmp_path / 'bt.db'
    store = TranscriptStore(str(db_path))
    sid = store.new_session()
    direct = DirectTurns(store)
    args = (sid, 'req-1', 0, 'claude', 'fixture', MAC)
    ticket = direct.begin(*args)
    assert direct.begin(*args) == ticket
    done = (ticket.turn_id, ticket.revision, 'completed', 'reply', None)
    receipt = direct.finish(*done)
    store.close()
    store = TranscriptStore(str(db_path))
    reopened = DirectTurns(store)
    assert reopened.finish(*done) == receipt
    assert store.turn_count(sid) == 2
    assert [(t.role, t.text) for t in store.history(sid)] == [('user', 'fixture'), ('bt', 'reply')]
    store.close()


def test_restart_before_finish_keeps_the_reservation(tmp_path):
    path = str(tmp_path / 'bt.db')
    store = TranscriptStore(path)
    args = ('', 'req-1', 0, 'claude', 'hi', MAC)
    ticket = DirectTurns(store).begin(*args)
    store.close()
    store = TranscriptStore(path)
    direct = DirectTurns(store)
    with pytest.raises(RuntimeError, match='busy'):
        with store.conversation(ticket.session_id):
            pass
    assert direct.begin(*args) == ticket
    direct.finish(ticket.turn_id, ticket.revision, 'completed', 'reply', None)
    assert store.turn_count(ticket.session_id) == 2
    with store.conversation(ticket.session_id):
        pass
    store.close()


def test_first_request_creates_one_conversation(store, direct):
    ticket = direct.begin('', 'req-1', 0, 'codex', 'hi', MAC)
    assert direct.begin('', 'req-1', 0, 'codex', 'hi', MAC) == ticket
    assert direct.begin(ticket.session_id, 'req-1', 0, 'codex', 'hi', MAC) == ticket
    assert _rows(store) == [1, 1, 1]
    assert store.conversation_provider(ticket.session_id) == ('codex', None)
    _refused(store, 'conflict', direct.begin, '', 'req-2', 3, 'claude', 'hi', MAC)


def test_competing_starts_reserve_once(store, direct):
    sid = store.new_session()

    def start(n):
        try:
            return direct.begin(sid, f'req-{n}', 0, 'claude', 'hi', MAC)
        except DirectError as exc:
            return exc.code

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(start, range(8)))
    assert results.count('busy') == 7
    assert store.turn_count(sid) == 1


def test_a_request_id_cannot_be_reused_for_something_else(store, direct):
    sid = store.new_session()
    direct.begin(sid, 'req-1', 0, 'claude', 'hi', MAC)
    for args in (
        (sid, 'req-1', 0, 'claude', 'other', MAC),
        (sid, 'req-1', 0, 'codex', 'hi', MAC),
        (sid, 'req-1', 1, 'claude', 'hi', MAC),
        ('', 'req-1', 0, 'claude', 'hi', MAC),
    ):
        _refused(store, 'conflict', direct.begin, *args)


def test_finish_must_match_the_ticket_and_the_first_result(store, direct):
    ticket = direct.begin('', 'req-1', 0, 'claude', 'hi', MAC)
    _refused(store, 'conflict', direct.finish, ticket.turn_id, 0, 'completed', 'reply', None)
    _refused(store, 'invalid', direct.finish, ticket.turn_id, 1, 'completed', '  ', None)
    _refused(store, 'invalid', direct.finish, ticket.turn_id, 1, 'running', 'reply', None)
    _refused(store, 'not_found', direct.finish, 'missing', 1, 'completed', 'reply', None)
    direct.finish(ticket.turn_id, 1, 'completed', 'reply', 'ref')
    _refused(store, 'conflict', direct.finish, ticket.turn_id, 1, 'completed', 'changed', 'ref')
    _refused(store, 'conflict', direct.finish, ticket.turn_id, 1, 'completed', 'reply', 'other')
    _refused(store, 'conflict', direct.finish, ticket.turn_id, 1, 'failed', 'reply', 'ref')


STEPS = (
    {'kind': 'reasoning', 'name': '', 'worked': None},
    {'kind': 'tool', 'name': 'memory_search', 'worked': False},
)


def test_steps_stay_with_the_reply(tmp_path):
    path = str(tmp_path / 'bt.db')
    store = TranscriptStore(path)
    ticket = DirectTurns(store).begin('', 'req-1', 0, 'claude', 'hi', MAC)
    DirectTurns(store).finish(ticket.turn_id, 1, 'completed', 'reply', None, STEPS)
    store.close()
    store = TranscriptStore(path)
    assert [t.steps for t in store.shown_history(ticket.session_id)] == [(), STEPS]
    store.close()


def test_a_repeated_finish_keeps_the_first_steps(store, direct):
    # Steps only describe the reply, so a difference in them never costs the app its receipt.
    ticket = direct.begin('', 'req-1', 0, 'claude', 'hi', MAC)
    done = (ticket.turn_id, 1, 'completed', 'reply', None)
    receipt = direct.finish(*done, STEPS)
    assert direct.finish(*done, STEPS) == direct.finish(*done) == receipt
    assert [t.steps for t in store.history(ticket.session_id)] == [(), STEPS]


def test_another_profile_is_kept_out(store, direct):
    ticket = direct.begin('', 'req-1', 0, 'claude', 'hi', MAC)
    _refused(store, 'busy', direct.begin, ticket.session_id, 'req-1', 1, 'claude', 'hi', 'other-mac')
    _refused(store, 'not_found', direct.status, 'other-mac', request_id='req-1')
    _refused(store, 'conflict', direct.require_owner, ticket.turn_id, 'other-mac')
    direct.require_owner(ticket.turn_id, MAC)
    assert direct.status('other-mac', session_id=ticket.session_id).ticket is None


def test_stale_revision_reports_the_current_one(store, direct):
    sid = store.new_session()
    store.add_turn(sid, 'user', 'from the web')
    store.add_turn(sid, 'bt', 'answer')
    assert _refused(store, 'conflict', direct.begin, sid, 'req-1', 0, 'claude', 'hi', MAC).revision == 2
    assert direct.begin(sid, 'req-1', 2, 'claude', 'hi', MAC).revision == 3
    _refused(store, 'not_found', direct.begin, 'missing', 'req-2', 0, 'claude', 'hi', MAC)


def test_an_abandoned_turn_stays_open_until_its_owner_cancels(store, direct):
    ticket = direct.begin('', 'req-1', 0, 'claude', 'hi', MAC)
    sid = ticket.session_id
    _refused(store, 'busy', direct.begin, sid, 'req-2', 1, 'claude', 'again', MAC)
    assert direct.status(MAC, session_id=sid).ticket == ticket
    receipt = direct.cancel(ticket.turn_id)
    assert (receipt.status, receipt.revision, receipt.reply_id) == ('cancelled', 1, None)
    assert direct.cancel(ticket.turn_id) == receipt
    _refused(store, 'conflict', direct.finish, ticket.turn_id, 1, 'completed', 'late', None)
    assert [t.role for t in store.history(sid)] == ['user']
    assert direct.begin(sid, 'req-2', 1, 'claude', 'again', MAC).revision == 2


def test_cancel_after_finish_keeps_the_reply(store, direct):
    ticket = direct.begin('', 'req-1', 0, 'claude', 'hi', MAC)
    receipt = direct.finish(ticket.turn_id, 1, 'completed', 'reply', None)
    assert direct.cancel(ticket.turn_id) == receipt
    assert store.turn_count(ticket.session_id) == 2


def test_a_failed_turn_keeps_its_partial_text_out_of_the_conversation(store, direct):
    ticket = direct.begin('', 'req-1', 0, 'claude', 'hi', MAC)
    done = (ticket.turn_id, 1, 'failed', 'half an ans', None)
    receipt = direct.finish(*done)
    assert (receipt.status, receipt.revision, receipt.reply_id) == ('failed', 1, None)
    assert direct.finish(*done) == receipt
    assert [t.role for t in store.history(ticket.session_id)] == ['user']
    assert store._conn.execute('SELECT partial FROM direct_turns').fetchone() == ('half an ans',)


def test_direct_and_legacy_writers_exclude_each_other(store, direct):
    sid = store.new_session()
    with store.conversation(sid):
        _refused(store, 'busy', direct.begin, sid, 'req-1', 0, 'claude', 'hi', MAC)
    ticket = direct.begin(sid, 'req-1', 0, 'claude', 'hi', MAC)
    with pytest.raises(RuntimeError, match='busy'):
        with store.conversation(sid):
            pass
    direct.finish(ticket.turn_id, 1, 'completed', 'reply', None)
    with store.conversation(sid):
        pass


def test_resume_refs_belong_to_one_profile_and_provider(store, direct):
    first = direct.begin('', 'req-1', 0, 'claude', 'one', MAC)
    sid = first.session_id
    direct.finish(first.turn_id, 1, 'completed', 'two', 'mac-ref')
    assert store.native_ref(sid, 'claude') is None  # Firefly's own session must never resume it
    store.set_native_ref(sid, 'claude', 'firefly-ref')
    store.add_turn(sid, 'user', 'three')
    store.add_turn(sid, 'bt', 'four')

    def next_ticket(n, provider, profile):
        ticket = direct.begin(sid, f'n-{n}', store.turn_count(sid), provider, 'next', profile)
        direct.cancel(ticket.turn_id)
        return ticket.resume_ref, ticket.seen_revision

    assert next_ticket(1, 'claude', MAC) == ('mac-ref', 2)
    assert next_ticket(2, 'codex', MAC) == (None, 0)
    assert next_ticket(3, 'claude', 'other-mac') == (None, 0)


def test_history_is_bounded_and_replays_the_same(store, direct):
    sid = store.new_session()
    for i in range(60):
        store.add_turn(sid, 'user' if i % 2 == 0 else 'bt', f'message {i}')
    ticket = direct.begin(sid, 'req-1', 60, 'claude', 'now', MAC)
    assert len(ticket.history) == direct_mod.HISTORY_TURNS
    assert ticket.history[-1] == {'role': 'user', 'text': 'now'}
    direct.finish(ticket.turn_id, 61, 'completed', 'x' * direct_mod.HISTORY_BYTES, None)
    assert direct.begin(sid, 'req-1', 60, 'claude', 'now', MAC).history == ticket.history
    after = direct.begin(sid, 'req-2', 62, 'claude', 'next', MAC)
    assert after.history == ({'role': 'user', 'text': 'next'},)


def test_begin_names_a_branch_that_exists(store, direct):
    sid = store.new_session()
    _refused(store, 'not_found', direct.begin, sid, 'req-1', 0, 'claude', 'hi', MAC, 'other')
    _refused(store, 'not_found', direct.begin, '', 'req-1', 0, 'claude', 'hi', MAC, 'other')
    ticket = direct.begin(sid, 'req-1', 0, 'claude', 'hi', MAC, 'main')
    assert ticket.branch_id == direct.status(MAC, session_id=sid).branch_id == 'main'
    assert direct.cancel(ticket.turn_id).branch_id == 'main'


def test_a_failure_part_way_leaves_nothing_behind(store, direct):
    sid = store.new_session()
    store._conn.execute("CREATE TRIGGER stop BEFORE INSERT ON direct_turns BEGIN SELECT RAISE(ABORT, 'disk'); END")
    with pytest.raises(sqlite3.Error):
        direct.begin(sid, 'req-1', 0, 'claude', 'hi', MAC)
    store.add_turn(sid, 'user', 'later')  # commits, and must not bring the failed start with it
    assert [t.text for t in store.history(sid)] == ['later']


# ---- /runtime/v1/ws ----

@pytest.fixture
def client(monkeypatch):
    db = TranscriptStore(':memory:')
    monkeypatch.setattr(gateway, 'store', db)
    monkeypatch.setattr(chat_ws, 'store', db)
    monkeypatch.setattr('bt.transcript.store._STORE', db)
    with TestClient(gateway.app, base_url='https://testserver') as c:
        yield c


def _hello(ws, profile=MAC):
    ws.send_json({'v': 2, 'type': 'hello', 'profile_id': profile})
    assert ws.receive_json()['type'] == 'ready'


def _begin(ws, **changes):
    ws.send_json({'v': 2, 'type': 'begin', 'session_id': '', 'branch_id': 'main', 'request_id': 'r1', 'revision': 0,
                  'provider': 'claude', 'text': 'hi', **changes})
    return ws.receive_json()


class Example(CommandArgs):
    note: str


def test_channel_matches_the_shared_fixture(client, monkeypatch):
    ids = iter(FIXTURE['ids'])
    monkeypatch.setattr(claude_models, 'BUILT_IN', json.dumps(FIXTURE['exchanges'][0]['receive']['claude_models']))
    monkeypatch.setitem(COMMANDS, 'example', Command(Example, lambda conn, profile, args: {'noted': args.note}))
    with gateway.store.transaction() as conn:
        conn.execute("UPDATE feed SET epoch = 'epoch-1'")
    monkeypatch.setattr(direct_mod, 'new_id', lambda: next(ids))
    monkeypatch.setattr('bt.gateway.direct.library_note', lambda text, limit: (f'About: {text}', 'Titles'))
    with client.websocket_connect('/runtime/v1/ws') as ws:
        for exchange in FIXTURE['exchanges']:
            ws.send_json(exchange['send'])
            assert ws.receive_json() == exchange['receive'], exchange['name']
        with pytest.raises(WebSocketDisconnect):  # an unsupported version ends the connection
            ws.receive_json()


def test_a_dropped_socket_keeps_the_turn(client):
    with client.websocket_connect('/runtime/v1/ws') as ws:
        _hello(ws)
        ticket = _begin(ws)
    sid = ticket['session_id']
    assert client.post('/chat', json={'text': 'hello', 'session_id': sid}).status_code == 409
    with client.websocket_connect('/runtime/v1/ws') as ws:
        _hello(ws)
        assert _begin(ws) == ticket
        ws.send_json({'v': 2, 'type': 'finish', 'turn_id': ticket['turn_id'], 'revision': 1,
                      'status': 'completed', 'text': 'reply', 'native_ref': None})
        assert ws.receive_json()['revision'] == 2
    assert [t['role'] for t in client.get('/history', params={'session_id': sid}).json()] == ['user', 'bt']


def _finish(ws, ticket, **changes):
    ws.send_json({'v': 2, 'type': 'finish', 'turn_id': ticket['turn_id'], 'revision': 1, 'status': 'completed',
                  'text': 'reply', 'native_ref': None, **changes})
    return ws.receive_json()


def test_history_shows_the_steps_of_a_direct_reply(client):
    with client.websocket_connect('/runtime/v1/ws') as ws:
        _hello(ws)
        ticket = _begin(ws)
        # A newer app may name a kind this server doesn't know. The reply matters more.
        steps = [{'kind': 'tool', 'name': 'load_skill', 'worked': True}, {'kind': 'new'}]
        assert _finish(ws, ticket, steps=steps)['type'] == 'receipt'
    rows = client.get('/history', params={'session_id': ticket['session_id']}).json()
    assert [r['steps'] for r in rows] == [[], [steps[0], {'kind': 'new', 'name': '', 'worked': None}]]


def test_an_app_from_before_steps_still_finishes(client):
    with client.websocket_connect('/runtime/v1/ws') as ws:
        _hello(ws)
        ticket = _begin(ws)
        assert _finish(ws, ticket)['type'] == 'receipt'
    rows = client.get('/history', params={'session_id': ticket['session_id']}).json()
    assert [r['steps'] for r in rows] == [[], []]


@pytest.mark.parametrize('steps', [
    [{'kind': 'tool', 'name': 'x', 'worked': True, 'arguments': '{}'}],
    [{'kind': 'tool', 'name': 'x' * 129}],
    [{'kind': 'tool', 'worked': 'yes'}],
    [{'name': 'x'}],
    [{'kind': 'tool'}] * 501,
])
def test_steps_hold_only_a_kind_a_name_and_a_result(client, steps):
    with client.websocket_connect('/runtime/v1/ws') as ws:
        _hello(ws)
        ticket = _begin(ws)
        assert _finish(ws, ticket, steps=steps)['code'] == 'invalid'
        assert _finish(ws, ticket)['type'] == 'receipt'


def test_another_profile_cannot_finish_or_cancel(client):
    with client.websocket_connect('/runtime/v1/ws') as ws:
        _hello(ws)
        ticket = _begin(ws)
    with client.websocket_connect('/runtime/v1/ws') as ws:
        _hello(ws, 'other-mac')
        for frame in (
            {'type': 'cancel'},
            {'type': 'finish', 'revision': 1, 'status': 'completed', 'text': 'x', 'native_ref': None},
        ):
            ws.send_json({'v': 2, 'turn_id': ticket['turn_id'], **frame})
            assert ws.receive_json()['code'] == 'conflict'
    assert len(client.get('/history', params={'session_id': ticket['session_id']}).json()) == 1


@pytest.mark.parametrize('raw', ['not json', '[]', '{}', '{"v": 2, "type": "begin"}', '{"v": true, "type": "hello", "profile_id": "x"}'])
def test_hello_comes_first(client, raw):
    with client.websocket_connect('/runtime/v1/ws') as ws:
        ws.send_text(raw)
        assert ws.receive_json()['type'] == 'error'
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()


def test_bad_values_are_refused_without_closing(client):
    with client.websocket_connect('/runtime/v1/ws') as ws:
        _hello(ws)
        for changes in ({'text': ' '}, {'provider': 'ollama'}, {'revision': -1}, {'request_id': ''}, {'text': 'x' * 16001}):
            assert _begin(ws, **changes)['code'] == 'invalid'
        ws.send_bytes(b'\x00')
        assert ws.receive_json()['code'] == 'invalid'
        assert _begin(ws)['type'] == 'ticket'


def _sync(ws, epoch='', after=0):
    ws.send_json({'v': 2, 'type': 'sync', 'epoch': epoch, 'after': after})
    return ws.receive_json()


def test_changes_arrive_live_after_a_sync(client):
    with client.websocket_connect('/runtime/v1/ws') as ws:
        _hello(ws)
        page = _sync(ws)
        sid = gateway.store.new_session()
        pushed = ws.receive_json()
        assert (pushed['type'], pushed['live'], pushed['epoch']) == ('changes', True, page['epoch'])
        assert [e['id'] for e in pushed['entries']] == [f'{sid}/main']
        gateway.store.add_turn(sid, 'user', 'from the web')
        later = ws.receive_json()
        assert later['seq'] > pushed['seq']
        assert [e['revision'] for e in later['entries']] == [1]


def test_nothing_is_pushed_before_a_sync(client):
    with client.websocket_connect('/runtime/v1/ws') as ws:
        _hello(ws)
        gateway.store.new_session()
        assert _begin(ws)['type'] == 'ticket'


def test_live_changes_wait_for_the_last_page(client, monkeypatch):
    monkeypatch.setattr('bt.transcript.changes.PAGE', 2)
    ids = [gateway.store.new_session() for _ in range(3)]
    with client.websocket_connect('/runtime/v1/ws') as ws:
        _hello(ws)
        first = _sync(ws)
        assert first['more']
        late = gateway.store.new_session()
        second = _sync(ws, first['epoch'], first['seq'])
        assert not second['live']
        assert [e['state']['session_id'] for e in first['entries'] + second['entries']] == [*ids, late]


def test_a_closed_socket_stops_listening(client):
    before = gateway.store._listeners
    with client.websocket_connect('/runtime/v1/ws') as ws:
        _hello(ws)
        _sync(ws)
        assert len(gateway.store._listeners) == len(before) + 1
    assert gateway.store._listeners == before


def test_other_sites_are_refused(client):
    with client.websocket_connect('/runtime/v1/ws', headers={'origin': 'https://evil.example'}) as ws:
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 1008


def test_the_real_server_accepts_the_longest_reply(tmp_path):
    # uvicorn enforces its own frame limit, which TestClient never sees.
    with socket.socket() as free:
        free.bind(('127.0.0.1', 0))
        port = free.getsockname()[1]
    env = {**os.environ, 'BT_DB_PATH': str(tmp_path / 'bt.db'), 'BT_ENV_FILE': os.devnull, 'BT_HOST': '127.0.0.1'}
    code = f'from bt.main import run; run({port})'
    server = subprocess.Popen([sys.executable, '-c', code], cwd=Path(__file__).parents[1], env=env, stderr=subprocess.DEVNULL)
    try:
        for _ in range(150):
            try:
                ws = connect(f'ws://127.0.0.1:{port}/runtime/v1/ws', max_size=None)
                break
            except OSError:
                time.sleep(0.1)
        else:
            pytest.fail('the server did not start')
        with ws:
            def ask(**frame):
                ws.send(json.dumps({'v': 2, **frame}, ensure_ascii=False))
                return json.loads(ws.recv(timeout=10))
            ask(type='hello', profile_id=MAC)
            ticket = ask(type='begin', session_id='', branch_id='main', request_id='r1', revision=0, provider='claude', text='hi')
            receipt = ask(type='finish', turn_id=ticket['turn_id'], revision=1, status='completed',
                          text='\U0001f600' * 1_000_000, native_ref=None)
            assert receipt['type'] == 'receipt'
    finally:
        server.terminate()
        server.wait(10)


def test_a_long_reply_is_checked_once(monkeypatch):
    from bt.gateway import direct as direct_ws

    class Never:
        def validate_python(self, asked):
            raise AssertionError('_answer checks it')
    monkeypatch.setattr(direct_ws, 'Request', Never())
    assert direct_ws._deletes({'v': 2, 'type': 'finish', 'text': 'x' * 1000}) is None
