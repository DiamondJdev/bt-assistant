import logging
import time

import pytest
from fastapi.testclient import TestClient

from bt import config
from bt.gateway import gateway
from bt.llm import codex_login, codex_rpc
from bt.llm.codex_login import LOGIN_CANCELLED, LOGIN_FAILED, CodexLogin
from bt.llm.status import STATUS, ProviderStatus
from bt.transcript.store import TranscriptStore
from fakes.codex_replay import FAKE_CODEX, fake_argv, sent, use_fixture

LOGIN = '00000000-0000-7000-8000-000000000009'
CODE = 'WXYZ-1234'
URL = 'https://auth.example.invalid/codex/device'
START = [
	{'replay': 'expect', 'method': 'account/login/start'},
	{'id': '@', 'result': {'type': 'chatgptDeviceCode', 'loginId': LOGIN, 'userCode': CODE, 'verificationUrl': URL}},
]


@pytest.fixture
def client(monkeypatch, tmp_path):
	monkeypatch.setenv('BT_DB_PATH', str(tmp_path / 'bt.sqlite3'))
	monkeypatch.setenv('BT_CODEX_BIN', FAKE_CODEX)
	monkeypatch.setattr(config, '_config', None)
	monkeypatch.setattr(gateway, 'store', TranscriptStore(':memory:'))
	monkeypatch.setattr(codex_rpc, 'APP_SERVER', codex_rpc.AppServer(fake_argv))
	monkeypatch.setattr(codex_login, 'CODEX_LOGIN', CodexLogin())
	STATUS._cache.clear()
	with TestClient(gateway.app, base_url='https://testserver') as c:
		yield c
	STATUS._cache.clear()


def poll(client, until_state, secs=3.0):
	deadline = time.monotonic() + secs
	while time.monotonic() < deadline:
		body = client.get('/providers/codex/login').json()
		if body['state'] == until_state:
			return body
		time.sleep(0.02)
	raise AssertionError(f'login never reached {until_state}')


def test_start_returns_code_and_url(client, monkeypatch, tmp_path):
	log = use_fixture(monkeypatch, tmp_path, START)
	body = client.post('/providers/codex/login').json()
	assert body == {'login_id': LOGIN, 'user_code': CODE, 'verification_url': URL, 'state': 'pending', 'message': None}
	assert sent(log, 'account/login/start')[0]['params'] == {'type': 'chatgptDeviceCode'}


def test_start_while_pending_returns_the_same_login(client, monkeypatch, tmp_path):
	log = use_fixture(monkeypatch, tmp_path, START)
	first = client.post('/providers/codex/login').json()
	second = client.post('/providers/codex/login').json()
	assert first['login_id'] == second['login_id'] == LOGIN
	assert len(sent(log, 'account/login/start')) == 1


def test_completion_succeeds_and_refreshes_status(client, monkeypatch, tmp_path):
	use_fixture(monkeypatch, tmp_path, START + [
		{'replay': 'sleep', 'secs': 0.2},
		{'method': 'account/login/completed', 'params': {'loginId': LOGIN, 'success': True, 'error': None}},
	])
	STATUS._cache['codex'] = (time.time(), ProviderStatus('codex', True, '0.175.0', False, None, 'error'))
	client.post('/providers/codex/login')
	body = poll(client, 'succeeded')
	assert body['message'] is None
	assert 'codex' not in STATUS._cache


def test_failed_completion_uses_generic_message(client, monkeypatch, tmp_path):
	use_fixture(monkeypatch, tmp_path, START + [
		{'replay': 'sleep', 'secs': 0.2},
		{'method': 'account/login/completed', 'params': {'loginId': LOGIN, 'success': False, 'error': 'device code expired at 12:00'}},
	])
	client.post('/providers/codex/login')
	body = poll(client, 'failed')
	assert body['message'] == LOGIN_FAILED


def test_completion_for_another_login_is_ignored(client, monkeypatch, tmp_path):
	use_fixture(monkeypatch, tmp_path, START + [
		{'method': 'account/login/completed', 'params': {'loginId': 'someone-else', 'success': True}},
	])
	client.post('/providers/codex/login')
	time.sleep(0.2)
	assert client.get('/providers/codex/login').json()['state'] == 'pending'


def test_cancel_sends_cancel(client, monkeypatch, tmp_path):
	log = use_fixture(monkeypatch, tmp_path, START)
	client.post('/providers/codex/login')
	body = client.delete('/providers/codex/login').json()
	assert (body['state'], body['message']) == ('failed', LOGIN_CANCELLED)
	assert sent(log, 'account/login/cancel')[0]['params'] == {'loginId': LOGIN}


def test_an_unanswered_cancel_leaves_the_app_server_running(client, monkeypatch, tmp_path):
	monkeypatch.setattr(codex_login, 'CANCEL_SECS', 0.1)
	use_fixture(monkeypatch, tmp_path, START + [{'replay': 'expect', 'method': 'account/login/cancel'}])
	client.post('/providers/codex/login')
	codex_rpc.APP_SERVER._timeout = 0.2
	body = client.delete('/providers/codex/login').json()
	assert (body['state'], body['message']) == ('failed', LOGIN_CANCELLED)
	assert codex_rpc.APP_SERVER._process.returncode is None


def test_no_login_is_404(client):
	assert client.get('/providers/codex/login').status_code == 404
	assert client.delete('/providers/codex/login').status_code == 404


def test_process_exit_fails_pending_login(client, monkeypatch, tmp_path):
	use_fixture(monkeypatch, tmp_path, START + [{'replay': 'sleep', 'secs': 0.2}, {'replay': 'exit', 'code': 1}])
	client.post('/providers/codex/login')
	assert poll(client, 'failed')['message'] == LOGIN_FAILED


def test_start_failure_is_503(client, monkeypatch, tmp_path):
	use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'account/login/start'},
		{'id': '@', 'error': {'code': -32600, 'message': 'boom'}},
	])
	response = client.post('/providers/codex/login')
	assert response.status_code == 503
	assert 'boom' not in response.text


def test_code_never_logged(client, monkeypatch, tmp_path, caplog):
	caplog.set_level(logging.DEBUG)
	use_fixture(monkeypatch, tmp_path, START + [
		{'replay': 'sleep', 'secs': 0.1},
		{'method': 'account/login/completed', 'params': {'loginId': LOGIN, 'success': True}},
	])
	client.post('/providers/codex/login')
	poll(client, 'succeeded')
	assert CODE not in caplog.text and URL not in caplog.text
