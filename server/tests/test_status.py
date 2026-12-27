import asyncio
import functools
import json
import os
import time
from dataclasses import replace

import pytest

from bt import config
from bt.llm import status as status_mod
from bt.llm.status import STATUS, StatusBoard, claude_status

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
async def test_errors_are_kept_briefly_and_cleared_by_invalidate(monkeypatch):
	monkeypatch.setenv('FAKE_CLAUDE_AUTH', '{"loggedIn": false}')
	assert (await STATUS.get('claude')).status == 'error'
	monkeypatch.delenv('FAKE_CLAUDE_AUTH')
	assert (await STATUS.get('claude')).status == 'error'
	STATUS.invalidate('claude')
	assert (await STATUS.get('claude')).status == 'ready'


@sync
async def test_concurrent_gets_share_one_check(monkeypatch, tmp_path):
	count = tmp_path / 'count'
	monkeypatch.setenv('FAKE_CLAUDE_COUNT', str(count))
	board = StatusBoard()  # a lock that has been waited on belongs to one event loop
	results = await asyncio.gather(*(board.get('claude') for _ in range(5)))
	assert all(r.status == 'ready' for r in results)
	assert len(count.read_text().splitlines()) == 2  # --version and auth status, once


def _sign_in(monkeypatch, email, org):
	monkeypatch.setenv('FAKE_CLAUDE_AUTH', json.dumps({
		'loggedIn': True, 'authMethod': 'claude.ai', 'subscriptionType': 'pro', 'email': email, 'orgId': org,
	}))


A = ('a@example.com', 'org-a')
B = ('b@example.com', 'org-b')


async def _checked(monkeypatch, board, account):
	_sign_in(monkeypatch, *account)
	board.invalidate('claude')
	s = await board.get('claude')
	return s.status, s.reset_at


# The check that follows a limit runs even with nobody listening.
async def _limit(board, reset):
	board.mark_limited('claude', reset)
	await asyncio.gather(*board._tasks)


@pytest.mark.parametrize('other', [B, ('a@example.com', 'org-b')])
@sync
async def test_a_limit_applies_only_to_the_claude_account_that_hit_it(monkeypatch, other):
	board = StatusBoard()
	reset = time.time() + 60
	assert await _checked(monkeypatch, board, A) == ('ready', None)
	await _limit(board, reset)
	assert await _checked(monkeypatch, board, other) == ('ready', None)
	assert await _checked(monkeypatch, board, A) == ('limited', reset)


@sync
async def test_a_limit_goes_to_the_account_signed_in_now_not_the_last_one_checked(monkeypatch):
	board = StatusBoard()
	reset = time.time() + 60
	await _checked(monkeypatch, board, A)
	_sign_in(monkeypatch, *B)
	await _limit(board, reset)
	assert await _checked(monkeypatch, board, B) == ('limited', reset)
	assert await _checked(monkeypatch, board, A) == ('ready', None)


@sync
async def test_a_completed_turn_clears_only_its_own_accounts_limit(monkeypatch):
	board = StatusBoard()
	reset = time.time() + 60
	await _checked(monkeypatch, board, A)
	await _limit(board, reset)
	await _checked(monkeypatch, board, B)
	board.clear_limited('claude')
	assert await _checked(monkeypatch, board, A) == ('limited', reset)
	board.clear_limited('claude')
	assert await _checked(monkeypatch, board, A) == ('ready', None)


@sync
async def test_each_account_keeps_its_own_limit(monkeypatch):
	board = StatusBoard()
	first, second = time.time() + 120, time.time() + 60
	await _checked(monkeypatch, board, A)
	await _limit(board, first)
	await _checked(monkeypatch, board, B)
	await _limit(board, second)
	assert await _checked(monkeypatch, board, A) == ('limited', first)
	assert await _checked(monkeypatch, board, B) == ('limited', second)


@sync
async def test_a_late_listener_hears_each_accounts_reset(monkeypatch):
	board = StatusBoard()
	await _checked(monkeypatch, board, A)
	await _limit(board, time.time() + 60)
	await _checked(monkeypatch, board, B)
	await _limit(board, time.time() + 120)
	heard = []
	board.listen(lambda statuses: heard.append(statuses[0].status))
	b_timer = board._timers['claude'].when()
	assert (await _checked(monkeypatch, board, A))[0] == 'limited'
	await asyncio.gather(*board._tasks)
	assert board._timers['claude'].when() < b_timer - 30  # A's reset, not B's
	board._limited = {k: time.time() for k in board._limited}
	board._at_reset('claude')
	await asyncio.gather(*board._tasks)
	assert heard[-1] == 'ready' and board._timers == {}


@sync
async def test_a_check_overtaken_by_a_limit_does_not_claim_it(monkeypatch):
	board = StatusBoard()
	reset = time.time() + 60
	_sign_in(monkeypatch, *A)
	check = board._check

	async def switched(key):
		found = await check(key)
		monkeypatch.setattr(board, '_check', check)
		_sign_in(monkeypatch, *B)
		board.mark_limited('claude', reset)
		return found

	monkeypatch.setattr(board, '_check', switched)
	assert (await board.get('claude')).status == 'limited'
	await asyncio.gather(*board._tasks)
	assert await _checked(monkeypatch, board, A) == ('ready', None)
	assert await _checked(monkeypatch, board, B) == ('limited', reset)


@sync
async def test_the_account_stays_out_of_what_clients_and_logs_see(monkeypatch):
	_sign_in(monkeypatch, 'a@example.com', 'org-a')
	s = await claude_status(FAKE)
	assert set(s.wire()) == {
		'key', 'installed', 'version', 'signed_in', 'account_label', 'status', 'reset_at', 'message',
	}
	assert 'account=' not in repr(s) and 'a@example.com' not in repr(s) and 'org-a' not in repr(s)


# -- codex --

from bt.llm import codex_rpc
from bt.llm.codex import CodexProvider
from bt.llm.status import CODEX_CHECK_FAILED, CODEX_NOT_CHATGPT, CODEX_NOT_INSTALLED, CODEX_SIGNED_OUT, codex_status
from fakes.codex_replay import FAKE_CODEX, fake_argv, read_log, until, use_fixture

SIGNED_OUT_ACCOUNT = '{"account": null, "requiresOpenaiAuth": true}'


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


# The Mac app's Settings cuts this hint off by its text (ProviderStatus.settingsMessage in BTKit).
@pytest.mark.parametrize('message', [CODEX_SIGNED_OUT, CODEX_NOT_CHATGPT])
def test_codex_sign_in_hint_is_the_one_settings_drops(message):
	assert message.endswith(". Sign in from BT's settings in the Mac app.")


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


def test_a_late_account_answer_leaves_running_turns_alone(codex_server, monkeypatch, tmp_path):
	monkeypatch.setattr(status_mod, 'CLI_TIMEOUT_SECS', 1)
	codex_server._timeout = 1
	use_fixture(monkeypatch, tmp_path, [{'replay': 'expect', 'method': 'account/read'}])

	async def go():
		sink = object()
		await codex_server.ensure()
		codex_server.attach('t1', sink)  # a chat is on it
		process = codex_server._process
		try:
			assert (await codex_status(FAKE_CODEX)).message == CODEX_CHECK_FAILED
			assert codex_server._process is process and process.returncode is None
			codex_server.detach('t1', sink)
			await until(lambda: process.returncode is not None)  # a stuck one is replaced once no chat needs it
		finally:
			codex_server._sinks.clear()
			await codex_server.close()
	asyncio.run(go())


def test_a_late_account_answer_ends_a_sign_in_it_stops(codex_server, monkeypatch, tmp_path):
	monkeypatch.setattr(status_mod, 'CLI_TIMEOUT_SECS', 1)
	codex_server._timeout = 1
	use_fixture(monkeypatch, tmp_path, [{'replay': 'expect', 'method': 'account/read'}])

	async def go():
		exits = []
		await codex_server.ensure()
		codex_server.on_global(codex_rpc.EXITED, exits.append)  # as a sign-in waiting for its code does
		try:
			assert (await codex_status(FAKE_CODEX)).message == CODEX_CHECK_FAILED
			await until(lambda: exits)
			assert len(exits) == 1
		finally:
			await codex_server.close()
	asyncio.run(go())


def test_codex_signed_out_while_the_app_server_runs(codex_server, monkeypatch, tmp_path):
	log = use_fixture(monkeypatch, tmp_path, [])

	async def go():
		try:
			assert (await STATUS.get('codex')).status == 'ready'
			process = codex_server._process
			monkeypatch.setenv('FAKE_CODEX_ACCOUNT', SIGNED_OUT_ACCOUNT)
			STATUS.invalidate('codex')
			s = await STATUS.get('codex')
			assert (s.status, s.signed_in, s.account_label, s.message) == ('error', False, None, CODEX_SIGNED_OUT)
			assert codex_server._process is process and process.returncode is None  # a turn may be running on it
		finally:
			await codex_server.close()
	asyncio.run(go())
	asked = [m for m in read_log(log) if m.get('login_status')]
	assert {m['codex_home'] for m in asked} == {config.get_config().codex_home}


def test_an_unreadable_codex_sign_in_is_not_ready(codex_server, monkeypatch):
	async def go():
		try:
			assert (await codex_status(FAKE_CODEX)).status == 'ready'
			monkeypatch.setenv('FAKE_CODEX_LOGIN_ERROR', 'Error checking login status: private detail')
			return await codex_status(FAKE_CODEX)
		finally:
			await codex_server.close()
	s = asyncio.run(go())
	assert (s.status, s.signed_in, s.message) == ('error', False, CODEX_CHECK_FAILED)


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


# ---- phase 5: pushing status changes ----

from bt.llm.status import ProviderStatus


def _board(monkeypatch, statuses):
	board = StatusBoard()
	calls = []

	async def check(key):
		calls.append(key)
		return statuses[key]

	monkeypatch.setattr(board, '_check', check)
	return board, calls


def _ready(key):
	return ProviderStatus(key, True, '1', True, None, 'ready')


@sync
async def test_listener_hears_a_change_once(monkeypatch):
	board, _ = _board(monkeypatch, {'claude': _ready('claude')})
	heard = []
	board.listen(heard.append)
	await board.get('claude')
	await board.get('claude')
	assert heard == [[_ready('claude')]]


@pytest.mark.parametrize('ask', ['shown', 'all'])
@sync
async def test_a_slow_check_does_not_hold_up_the_other_provider(monkeypatch, ask):
	board, claude_done = StatusBoard(), asyncio.Event()

	async def check(key):
		if key == 'codex':
			await claude_done.wait()  # or this would never end
		return _ready(key)

	monkeypatch.setattr(board, '_check', check)
	slow = asyncio.create_task(board.get('codex'))
	await asyncio.sleep(0)
	assert (await asyncio.wait_for(board.get('claude'), 1)).status == 'ready'
	claude_done.set()
	await slow

	both = asyncio.Barrier(2)

	async def together(key):
		await both.wait()
		return _ready(key)

	board._cache.clear()
	monkeypatch.setattr(board, '_check', together)
	assert [s.key for s in await asyncio.wait_for(getattr(board, ask)(), 1)] == ['claude', 'codex']


@sync
async def test_a_check_overtaken_by_invalidate_is_not_kept(monkeypatch):
	board = StatusBoard()
	started, go_on = asyncio.Event(), asyncio.Event()
	answers = [replace(_ready('codex'), signed_in=False, status='error'), _ready('codex')]

	async def check(key):
		answer = answers.pop(0)
		started.set()
		await go_on.wait()
		return answer

	monkeypatch.setattr(board, '_check', check)
	first = asyncio.create_task(board.get('codex'))
	await started.wait()
	board.invalidate('codex')
	go_on.set()
	await first
	assert (await board.get('codex')).status == 'ready'


@sync
async def test_mark_limited_pushes_limited_then_ready_at_reset(monkeypatch):
	board, _ = _board(monkeypatch, {'claude': _ready('claude')})
	heard = []
	board.listen(lambda statuses: heard.append(statuses[0].status))
	await board.get('claude')
	board.mark_limited('claude', time.time() + 0.05)
	await asyncio.sleep(0.2)
	assert heard == ['ready', 'limited', 'ready']


@sync
async def test_listener_added_after_the_limit_hears_ready_at_reset(monkeypatch):
	board, calls = _board(monkeypatch, {'claude': _ready('claude')})
	board.mark_limited('claude', time.time() + 0.1)
	heard = []
	for _ in range(2):  # two sockets still share one check at reset
		board.listen(lambda statuses: heard.append(statuses[0].status))
	assert (await board.get('claude')).status == 'limited'
	board._cache.clear()
	calls.clear()
	await asyncio.sleep(0.3)
	assert heard == ['limited', 'limited', 'ready', 'ready']
	assert calls == ['claude']


# A socket reads the statuses first and listens a moment later.
@sync
async def test_listener_added_just_after_the_reset_hears_ready(monkeypatch):
	board, _ = _board(monkeypatch, {'claude': _ready('claude')})
	board.mark_limited('claude', time.time() + 0.05)
	assert (await board.get('claude')).status == 'limited'
	await asyncio.sleep(0.1)
	heard = []
	board.listen(lambda statuses: heard.append(statuses[0].status))
	await asyncio.sleep(0.1)
	assert heard == ['ready']


@sync
async def test_reset_waits_again_when_the_clock_was_set_back(monkeypatch):
	board, _ = _board(monkeypatch, {'claude': _ready('claude')})
	heard = []
	board.listen(lambda statuses: heard.append(statuses[0].status))
	board.mark_limited('claude', time.time() + 0.1)
	board._timers['claude'].cancel()
	board._at_reset('claude')  # the timer fires early by the wall clock
	await asyncio.sleep(0.3)
	assert heard == ['limited', 'ready']


@sync
async def test_clear_limited_cancels_the_reset_timer(monkeypatch):
	board, _ = _board(monkeypatch, {'claude': _ready('claude')})
	board.listen(lambda statuses: None)
	board.mark_limited('claude', time.time() + 60)
	board.clear_limited('claude')
	assert board._timers == {}
	await asyncio.sleep(0)


@sync
async def test_an_error_shows_through_a_stored_limit(monkeypatch):
	signed_out = ProviderStatus('claude', True, '1', False, None, 'error', message='signed out')
	statuses = {'claude': signed_out}
	board, _ = _board(monkeypatch, statuses)
	reset = time.time() + 60
	board.mark_limited('claude', reset)
	assert await board.get('claude') == signed_out
	statuses['claude'] = _ready('claude')
	board.invalidate('claude')
	s = await board.get('claude')
	assert s.status == 'limited' and s.reset_at == reset


@sync
async def test_past_reset_time_schedules_no_timer(monkeypatch):
	board, _ = _board(monkeypatch, {'claude': _ready('claude')})
	board.listen(lambda statuses: None)
	board.mark_limited('claude', time.time() - 10)
	assert 'claude' not in board._timers
	await asyncio.sleep(0)


@sync
async def test_no_listener_means_no_background_check(monkeypatch):
	board, calls = _board(monkeypatch, {'codex': _ready('codex')})
	board.invalidate('codex')
	board.mark_limited('codex', time.time() + 60)
	await asyncio.sleep(0.01)
	assert calls == [] and board._timers == {}


@sync
async def test_shown_is_ollama_only_in_local_mode(monkeypatch):
	monkeypatch.setattr(config, '_config', replace(config.get_config(), local=True))
	board, _ = _board(monkeypatch, {'ollama': _ready('ollama')})
	assert [s.key for s in await board.shown()] == ['ollama']


@sync
async def test_shown_lists_both_subscriptions(monkeypatch):
	monkeypatch.setattr(config, '_config', replace(config.get_config(), local=False))
	board, _ = _board(monkeypatch, {'claude': _ready('claude'), 'codex': _ready('codex')})
	assert [s.key for s in await board.shown()] == ['claude', 'codex']


@sync
async def test_failing_listener_does_not_break_get(monkeypatch):
	board, _ = _board(monkeypatch, {'claude': _ready('claude')})

	def broken(statuses):
		raise RuntimeError('socket gone')

	heard = []
	board.listen(broken)
	board.listen(heard.append)
	assert (await board.get('claude')).status == 'ready'
	assert len(heard) == 1
