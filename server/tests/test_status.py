import asyncio
import functools
import json
import os
import time

import pytest

from bt import config
from bt.llm import status as status_mod
from bt.llm.status import STATUS, claude_status

def sync(fn):
	@functools.wraps(fn)
	def wrapper(*a, **kw):
		return asyncio.run(fn(*a, **kw))
	return wrapper


FAKE = os.path.join(os.path.dirname(__file__), 'fakes', 'claude')


@pytest.fixture(autouse=True)
def fake_claude(monkeypatch):
	monkeypatch.setenv('BT_CLAUDE_BIN', FAKE)
	monkeypatch.setattr(config, '_config', None)
	STATUS._cache.clear()
	STATUS._limited.clear()
	yield
	monkeypatch.setattr(config, '_config', None)
	STATUS._cache.clear()
	STATUS._limited.clear()


@sync
async def test_signed_in_subscription_is_ready():
	s = await claude_status(FAKE)
	assert s.status == 'ready' and s.installed and s.signed_in
	assert s.version == '2.1.330'
	assert s.account_label == 'pro'
	assert 'someone@example.com' not in json.dumps(s.wire())


@sync
async def test_logged_out_is_an_error_with_the_sign_in_command(monkeypatch):
	monkeypatch.setenv('FAKE_CLAUDE_AUTH', '{"loggedIn": false}')
	s = await claude_status(FAKE)
	assert s.status == 'error'
	assert 'claude auth login' in s.message


@sync
async def test_non_subscription_auth_is_rejected(monkeypatch):
	monkeypatch.setenv('FAKE_CLAUDE_AUTH', '{"loggedIn": true, "authMethod": "api-key"}')
	s = await claude_status(FAKE)
	assert s.signed_in is False and s.status == 'error'


@sync
async def test_missing_binary_is_not_installed():
	s = await claude_status('/nonexistent/claude')
	assert s.installed is False and s.status == 'error'
	assert s.message == 'The claude CLI is not installed.'


@sync
async def test_bad_json_is_an_error(monkeypatch):
	monkeypatch.setenv('FAKE_CLAUDE_AUTH', 'not json')
	s = await claude_status(FAKE)
	assert s.status == 'error' and s.message == "Could not check Claude's status."


@sync
async def test_hung_cli_times_out(monkeypatch):
	monkeypatch.setenv('FAKE_CLAUDE_SLEEP', '30')
	monkeypatch.setattr(status_mod, 'CLI_TIMEOUT_SECS', 0.2)
	s = await claude_status(FAKE)
	assert s.status == 'error'


@sync
async def test_status_is_cached_and_limited_overrides(monkeypatch, tmp_path):
	count = tmp_path / 'count'
	monkeypatch.setenv('FAKE_CLAUDE_COUNT', str(count))
	await STATUS.get('claude')
	first = len(count.read_text().splitlines())
	await STATUS.get('claude')
	assert len(count.read_text().splitlines()) == first
	reset = time.time() + 60
	STATUS.mark_limited('claude', reset)
	s = await STATUS.get('claude')
	assert s.status == 'limited' and s.reset_at == reset
	assert s.version == '2.1.330'
	STATUS.mark_limited('claude', time.time() - 1)
	assert (await STATUS.get('claude')).status == 'ready'


@sync
async def test_errors_are_rechecked_without_waiting(monkeypatch):
	monkeypatch.setenv('FAKE_CLAUDE_AUTH', '{"loggedIn": false}')
	assert (await STATUS.get('claude')).status == 'error'
	monkeypatch.delenv('FAKE_CLAUDE_AUTH')
	assert (await STATUS.get('claude')).status == 'ready'


@sync
async def test_concurrent_gets_share_one_check(monkeypatch, tmp_path):
	count = tmp_path / 'count'
	monkeypatch.setenv('FAKE_CLAUDE_COUNT', str(count))
	results = await asyncio.gather(*(STATUS.get('claude') for _ in range(5)))
	assert all(r.status == 'ready' for r in results)
	assert len(count.read_text().splitlines()) == 2  # --version and auth status, once


# -- codex --

from bt.llm import codex_rpc
from bt.llm.codex import CodexProvider
from bt.llm.status import CODEX_CHECK_FAILED, CODEX_NOT_CHATGPT, CODEX_NOT_INSTALLED, CODEX_SIGNED_OUT, codex_status
from fakes.codex_replay import FAKE_CODEX, fake_argv, until, use_fixture


@pytest.fixture
def codex_server(monkeypatch, tmp_path):
	monkeypatch.setenv('BT_DB_PATH', str(tmp_path / 'bt.sqlite3'))
	monkeypatch.setenv('BT_CODEX_BIN', FAKE_CODEX)
	monkeypatch.setattr(config, '_config', None)
	use_fixture(monkeypatch, tmp_path, [])
	server = codex_rpc.AppServer(fake_argv)
	monkeypatch.setattr(codex_rpc, 'APP_SERVER', server)
	yield server
	asyncio.run(server.close())


def test_codex_ready_with_chatgpt_plan(codex_server):
	async def go():
		try:
			return await codex_status(FAKE_CODEX)
		finally:
			await codex_server.close()
	s = asyncio.run(go())
	assert (s.key, s.status, s.version, s.account_label, s.signed_in) == ('codex', 'ready', '0.175.0', 'plus', True)
	assert 'someone@example.com' not in json.dumps(s.wire())


@pytest.mark.parametrize('account, message', [
	('{"account": null, "requiresOpenaiAuth": true}', CODEX_SIGNED_OUT),
	('{"account": {"type": "apiKey"}, "requiresOpenaiAuth": true}', CODEX_NOT_CHATGPT),
	('{"unexpected": 1}', CODEX_CHECK_FAILED),
])
def test_codex_not_ready(codex_server, monkeypatch, account, message):
	monkeypatch.setenv('FAKE_CODEX_ACCOUNT', account)
	async def go():
		try:
			return await codex_status(FAKE_CODEX)
		finally:
			await codex_server.close()
	s = asyncio.run(go())
	assert (s.status, s.message, s.signed_in) == ('error', message, False)


def test_api_key_account_is_not_ready(codex_server, monkeypatch):
	monkeypatch.setenv('FAKE_CODEX_ACCOUNT', '{"account": {"type": "apiKey"}, "requiresOpenaiAuth": true}')
	async def go():
		try:
			return await codex_status(FAKE_CODEX)
		finally:
			await codex_server.close()
	s = asyncio.run(go())
	assert s.status != 'ready'
	assert 'Mac app' in s.message


def test_codex_not_installed():
	s = asyncio.run(codex_status('/nonexistent/codex'))
	assert s.installed is False and s.message == CODEX_NOT_INSTALLED


def test_codex_check_failed_when_app_server_dies(codex_server, monkeypatch, tmp_path):
	use_fixture(monkeypatch, tmp_path, [{'replay': 'expect', 'method': 'account/read'}, {'replay': 'exit', 'code': 1}])
	s = asyncio.run(codex_status(FAKE_CODEX))
	assert (s.installed, s.message) == (True, CODEX_CHECK_FAILED)


def test_login_completed_invalidates_codex_status(codex_server, monkeypatch, tmp_path):
	count = tmp_path / 'count'
	monkeypatch.setenv('FAKE_CODEX_COUNT', str(count))
	CodexProvider(app_server=codex_server)
	use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'account/read'},
		{'id': '@', 'result': {'account': {'type': 'chatgpt', 'planType': 'pro'}, 'requiresOpenaiAuth': True}},
		{'replay': 'expect', 'method': 'go'},
		{'id': '@', 'result': {}},
		{'method': 'account/login/completed', 'params': {'loginId': 'l', 'success': True}},
	])

	async def go():
		try:
			assert (await STATUS.get('codex')).status == 'ready'
			await STATUS.get('codex')
			assert count.read_text().count('x') == 1  # cached
			await codex_server.request('go', None)
			await until(lambda: 'codex' not in STATUS._cache)
			await STATUS.get('codex')
			assert count.read_text().count('x') == 2
		finally:
			await codex_server.close()
	asyncio.run(go())


def test_all_lists_claude_then_codex(codex_server, monkeypatch):
	monkeypatch.setenv('BT_CLAUDE_BIN', FAKE)
	async def go():
		try:
			return [s.key for s in await STATUS.all()]
		finally:
			await codex_server.close()
	assert asyncio.run(go()) == ['claude', 'codex']
