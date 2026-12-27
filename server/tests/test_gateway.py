import asyncio
import os
import sqlite3
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient

from bt import config
from bt.gateway import gateway
from bt.llm.sessions import SESSIONS
from bt.llm.provider import Failure, TextDelta, TurnEnd
from bt.llm.status import STATUS
from bt.transcript.store import TranscriptStore
from fakes.provider import FakeProvider

FAKE_CLAUDE = os.path.join(os.path.dirname(__file__), 'fakes', 'claude')


@pytest.fixture
def client(monkeypatch):
    db = TranscriptStore(':memory:')
    monkeypatch.setattr(gateway, 'store', db)
    with TestClient(gateway.app, base_url='https://testserver') as c:
        yield c


def test_routes_are_open_without_credentials(client):
    assert client.get('/sessions').json() == []
    assert client.get('/sessions').headers['cache-control'] == 'no-store'
    assert client.post('/sessions').status_code == 200
    assert client.post('/auth/login', json={'token': 'x'}).status_code == 404


def test_cross_origin_requests_are_rejected(client):
    # Open access must not let websites the owner visits drive BT.
    assert client.post('/sessions', headers={'Origin': 'https://other.example'}).status_code == 403
    assert client.get('/sessions', headers={'Origin': 'https://other.example'}).status_code == 403


def test_same_host_origin_is_accepted_behind_tls_proxy(client):
    # Serve terminates TLS, so BT may see plain http for an https page.
    assert client.post('http://testserver/sessions', headers={'Origin': 'https://testserver'}).status_code == 200
    proxied = {'Host': '127.0.0.1:8080', 'X-Forwarded-Host': 'bt.example.ts.net', 'Origin': 'https://bt.example.ts.net'}
    assert client.post('/sessions', headers=proxied).status_code == 200
    proxied['Origin'] = 'https://other.example'
    assert client.post('/sessions', headers=proxied).status_code == 403


def test_sessions_chat_validation_and_unknown_ids(client, monkeypatch):
    provider = FakeProvider([[TextDelta('m1', 0, 'Hello pilot'), TurnEnd('completed')]])
    monkeypatch.setitem(SESSIONS._providers, 'claude', provider)
    assert client.post('/chat', json={'text': '   '}).status_code == 422
    assert client.post('/chat', json={'text': 'x' * 16001}).status_code == 422
    assert client.post('/chat', json={'text': 'hi', 'session_id': 'missing'}).status_code == 404
    assert client.get('/history?session_id=missing').status_code == 404
    sid = client.post('/sessions').json()['session_id']
    with gateway.store.conversation(sid):
        assert client.post('/chat', json={'text': 'hi', 'session_id': sid}).status_code == 409
    response = client.post('/chat', json={'text': 'hi', 'session_id': sid})
    assert response.status_code == 200
    assert [t['text'] for t in client.get('/history', params={'session_id': sid}).json()] == ['hi', 'Hello pilot']
    assert client.get('/sessions').json()[0]['id'] == sid


def test_failed_chat_preserves_session_and_can_be_retried(client, monkeypatch):
    async def fail(turn, io):
        raise RuntimeError('sensitive provider detail')
        yield
    provider = FakeProvider([fail])
    monkeypatch.setitem(SESSIONS._providers, 'claude', provider)
    response = client.post('/chat', json={'text': 'hi'})
    assert response.status_code == 502
    assert 'sensitive' not in response.text
    sid = response.json()['detail']['session_id']
    with gateway.store.conversation(sid):
        assert gateway.store.history(sid)[0].text == 'hi'


def test_readiness_checks_model_and_reports_dependency_failure(client, monkeypatch):
    monkeypatch.setattr(gateway, 'CONFIG', replace(gateway.CONFIG, local=True))
    async def tags(request):
        return httpx.Response(200, json={'models': [{'name': 'qwen3:8b'}]})
    original = httpx.AsyncClient
    monkeypatch.setattr(gateway.httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(tags), **kw))
    assert client.get('/ready').status_code == 200
    async def no_models(request):
        return httpx.Response(200, json={'models': []})
    monkeypatch.setattr(gateway.httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(no_models), **kw))
    assert client.get('/ready').status_code == 503
    assert client.get('/ready').json()['reason'] == 'Model qwen3:8b is not installed'
    async def down(request):
        raise httpx.ConnectError('refused')
    monkeypatch.setattr(gateway.httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(down), **kw))
    assert client.get('/ready').json()['reason'] == 'Ollama is not reachable'


def _claude_mode(monkeypatch, bin_path):
    monkeypatch.setenv('BT_CLAUDE_BIN', bin_path)
    monkeypatch.setattr(config, '_config', None)
    STATUS._cache.clear()
    STATUS._limited.clear()
    monkeypatch.setattr(gateway, 'CONFIG', replace(gateway.CONFIG, local=False))

    def no_http(**kw):
        raise AssertionError('readiness must not contact Ollama in claude mode')
    monkeypatch.setattr(gateway.httpx, 'AsyncClient', no_http)


def test_claude_readiness_reports_the_provider_without_contacting_ollama(client, monkeypatch):
    _claude_mode(monkeypatch, FAKE_CLAUDE)
    body = client.get('/ready').json()
    assert body['status'] == 'ready'
    assert body['providers'][0]['key'] == 'claude'


def test_readiness_checks_the_database_without_reading_the_chats(client, monkeypatch):
    _claude_mode(monkeypatch, FAKE_CLAUDE)
    asked = []
    gateway.store._conn.set_trace_callback(asked.append)
    assert client.get('/ready').status_code == 200
    assert asked and not any('sessions' in sql for sql in asked)
    gateway.store._conn.set_trace_callback(None)
    gateway.store.close()
    assert client.get('/ready').json()['reason'] == 'Server check failed'
    gateway.store = TranscriptStore(':memory:')  # for the client to close


def test_signed_out_claude_is_still_ready(client, monkeypatch):
    _claude_mode(monkeypatch, FAKE_CLAUDE)
    monkeypatch.setenv('FAKE_CLAUDE_AUTH', '{"loggedIn": false}')
    response = client.get('/ready')
    assert response.status_code == 200
    assert response.json()['providers'][0]['status'] == 'error'


def test_missing_claude_cli_is_unavailable(client, monkeypatch):
    _claude_mode(monkeypatch, '/nonexistent/claude')
    response = client.get('/ready')
    assert response.status_code == 503
    assert response.json()['reason'] == 'The claude CLI is not installed.'


def test_config_reports_selected_provider_and_model(client, monkeypatch):
    from bt.devui import routes
    local = replace(gateway.CONFIG, local=True)
    monkeypatch.setattr(gateway, 'CONFIG', local)
    assert client.get('/config').json() == {
        'voice_enabled': local.voice_enabled, 'provider': 'ollama', 'model': local.ollama_model,
    }
    cfg = replace(gateway.CONFIG, local=False)
    monkeypatch.setattr(gateway, 'CONFIG', cfg)
    monkeypatch.setattr(routes, 'CONFIG', cfg)
    assert client.get('/config').json() == {'voice_enabled': cfg.voice_enabled, 'provider': 'claude', 'model': 'default'}
    data = __import__('json').loads(routes.config().body)
    assert data['provider'] == 'claude' and data['model'] == 'default' and 'cloud_enabled' not in data


def test_memories_lists_the_index_without_bodies(client, monkeypatch, tmp_path):
    from bt.library import MemoryStore
    memories = MemoryStore(tmp_path)
    memories.write('lab-room', 'The CHEM lab is in room 210', 'Room 210, second floor.', type='user')
    monkeypatch.setattr(gateway, 'get_memory', lambda: memories)

    [entry] = client.get('/memories').json()

    assert entry['name'] == 'lab-room'
    assert entry['description'] == 'The CHEM lab is in room 210'
    assert entry['type'] == 'user'
    assert entry['updated']
    assert 'body' not in entry


def test_memories_that_cannot_be_read_say_so(client, monkeypatch):
    class Locked:
        def index(self):
            raise PermissionError('no')
    monkeypatch.setattr(gateway, 'get_memory', Locked)
    response = client.get('/memories')
    assert (response.status_code, response.json()['detail']) == (503, "BT can't read its memory folder.")


def test_one_failure_while_stopping_leaves_nothing_else_open(monkeypatch):
    closed = []

    async def fail():
        raise RuntimeError('would not close')

    async def app_server():
        closed.append('codex')
    db = TranscriptStore(':memory:')
    monkeypatch.setattr(gateway, 'store', db)
    monkeypatch.setattr(SESSIONS, 'close_all', fail)
    monkeypatch.setattr(gateway.codex_rpc.APP_SERVER, 'close', app_server)
    with pytest.raises(RuntimeError, match='would not close'):
        with TestClient(gateway.app):
            pass
    assert closed == ['codex']
    with pytest.raises(sqlite3.ProgrammingError):  # closed too
        db.list_sessions()


def test_startup_rejects_voice_without_local(monkeypatch):
    monkeypatch.setattr(gateway, 'CONFIG', replace(gateway.CONFIG, local=False, voice_enabled=True))
    with pytest.raises(ValueError):
        with TestClient(gateway.app):
            pass


def test_requests_can_be_listed_and_answered_over_http(client, monkeypatch):
    from bt import approvals
    from bt.transcript import actions
    monkeypatch.setattr(approvals.APPROVALS, '_store', gateway.store)
    row = client.portal.call(approvals.APPROVALS.queue, 'mcp', 'noop', 'noop {}', {})
    listed = client.get('/requests').json()
    assert [r['id'] for r in listed] == [row.id]
    assert 'arguments' not in listed[0]
    assert client.post(f'/requests/{row.id}', json={'decision': 'decline', 'feedback': 'no'}).status_code == 204
    assert actions.get(gateway.store, row.id).state == 'declined'
    again = client.post(f'/requests/{row.id}', json={'decision': 'accept'})
    assert again.status_code == 409
    assert again.json()['detail'] == 'That request was already answered.'
    assert client.post(f'/requests/{row.id}', json={'decision': 'maybe'}).status_code == 422
    assert client.get('/requests').json() == []


@pytest.fixture
def fake_codex(monkeypatch, tmp_path):
    from bt.llm import codex_rpc
    from fakes.codex_replay import FAKE_CODEX, fake_argv, use_fixture
    monkeypatch.setenv('BT_DB_PATH', str(tmp_path / 'bt.sqlite3'))
    monkeypatch.setenv('BT_CODEX_BIN', FAKE_CODEX)
    monkeypatch.setattr(config, '_config', None)
    use_fixture(monkeypatch, tmp_path, [])
    server = codex_rpc.AppServer(fake_argv)
    monkeypatch.setattr(codex_rpc, 'APP_SERVER', server)
    STATUS._cache.clear()
    STATUS._limited.clear()
    yield server
    STATUS._cache.clear()


def test_ready_reports_codex_when_selected(client, monkeypatch, fake_codex):
    monkeypatch.setattr(gateway, 'CONFIG', replace(gateway.CONFIG, local=False, provider='codex'))
    body = client.get('/ready').json()
    assert body['status'] == 'ready'
    assert [p['key'] for p in body['providers']] == ['codex']
    assert body['providers'][0]['status'] == 'ready'


def test_providers_lists_both(client, monkeypatch, fake_codex):
    monkeypatch.setenv('BT_CLAUDE_BIN', FAKE_CLAUDE)
    monkeypatch.setattr(config, '_config', None)
    body = client.get('/providers').json()
    assert [p['key'] for p in body] == ['claude', 'codex']
    assert all('email' not in p for p in body)


def test_providers_check_again_only_when_asked(client, monkeypatch, fake_codex, tmp_path):
    monkeypatch.setenv('BT_CLAUDE_BIN', FAKE_CLAUDE)
    monkeypatch.setattr(config, '_config', None)
    claude = lambda path: client.get(path).json()[0]['installed']
    assert claude('/providers') is True
    monkeypatch.setenv('BT_CLAUDE_BIN', str(tmp_path / 'missing'))
    monkeypatch.setattr(config, '_config', None)
    assert claude('/providers') is True
    assert claude('/providers?refresh=true') is False


def test_post_chat_accepts_provider_and_reports_fallback(client, monkeypatch):
    limit = Failure('usage_limit', 'limit', True, 1_900_000_000.0)
    monkeypatch.setitem(SESSIONS._providers, 'claude', FakeProvider([[TurnEnd('failed', limit)]], key='claude'))
    codex = FakeProvider([[TextDelta('m', 0, 'C1'), TurnEnd('completed')], [TextDelta('m', 0, 'C2'), TurnEnd('completed')]], key='codex')
    monkeypatch.setitem(SESSIONS._providers, 'codex', codex)
    picked = client.post('/chat', json={'text': 'hi', 'provider': 'codex'}).json()
    assert (picked['compute'], picked['provider'], picked['fallback']) == ('codex', 'codex', None)
    fell = client.post('/chat', json={'text': 'hi', 'provider': 'claude'}).json()
    assert (fell['compute'], fell['provider'], fell['fallback_from']) == ('codex', 'codex', 'claude')
    assert fell['fallback'] == {'from': 'claude', 'to': 'codex', 'kind': 'usage_limit', 'reset_at': 1_900_000_000.0}


def test_sessions_list_includes_provider(client, monkeypatch):
    codex = FakeProvider([[TextDelta('m', 0, 'C'), TurnEnd('completed')]], key='codex')
    monkeypatch.setitem(SESSIONS._providers, 'codex', codex)
    sid = client.post('/chat', json={'text': 'hi', 'provider': 'codex'}).json()['session_id']
    [row] = [r for r in client.get('/sessions').json() if r['id'] == sid]
    assert (row['provider'], row['fallback_from']) == ('codex', None)
