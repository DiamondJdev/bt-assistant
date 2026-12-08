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
