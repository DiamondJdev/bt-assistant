import asyncio
import functools
import logging
import os

import pytest

from bt import config
from bt.llm.codex_rpc import AppServer, AppServerGone, RpcError
from fakes.codex_replay import fake_argv, read_log, sent, until, use_fixture


def sync(fn):
	@functools.wraps(fn)
	def wrapper(*a, **kw):
		return asyncio.run(fn(*a, **kw))
	return wrapper


@pytest.fixture(autouse=True)
def state_dir(monkeypatch, tmp_path):
	monkeypatch.setenv('BT_DB_PATH', str(tmp_path / 'bt.sqlite3'))
	monkeypatch.setattr(config, '_config', None)
	yield tmp_path
	monkeypatch.setattr(config, '_config', None)


class Sink:
	def __init__(self):
		self.notes: list[tuple[str, dict]] = []
		self.exits = 0

	def on_notification(self, method, params):
		self.notes.append((method, params))

	async def on_request(self, method, params):
		return {}

	def on_exit(self):
		self.exits += 1


@sync
async def test_handshake_runs_once(monkeypatch, tmp_path):
	log = use_fixture(monkeypatch, tmp_path, [])
	server = AppServer(fake_argv)
	await asyncio.gather(server.ensure(), server.ensure())
	await until(lambda: sent(log, 'initialized'))
	await server.close()
	assert len(sent(log, 'initialize')) == 1
	assert len(sent(log, 'initialized')) == 1
	assert sent(log, 'initialize')[0]['params']['clientInfo']['name'] == 'bt'


@sync
async def test_request_returns_result_and_raises_rpc_error(monkeypatch, tmp_path):
	use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'thread/start'},
		{'id': '@', 'result': {'thread': {'id': 't1'}}},
		{'replay': 'expect', 'method': 'thread/resume'},
		{'id': '@', 'error': {'code': -32600, 'message': 'no rollout found'}},
	])
	server = AppServer(fake_argv)
	await server.ensure()
	assert await server.request('thread/start', {}) == {'thread': {'id': 't1'}}
	with pytest.raises(RpcError) as caught:
		await server.request('thread/resume', {'threadId': 't1'})
	assert caught.value.code == -32600
	await server.close()


@sync
async def test_notifications_route_by_thread(monkeypatch, tmp_path):
	use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'go'},
		{'id': '@', 'result': {}},
		{'method': 'item/agentMessage/delta', 'params': {'threadId': 't2', 'itemId': 'i', 'delta': 'hi'}},
		{'method': 'item/agentMessage/delta', 'params': {'threadId': 't1', 'itemId': 'i', 'delta': 'yo'}},
	])
	server = AppServer(fake_argv)
	await server.ensure()
	one, two = Sink(), Sink()
	server.attach('t1', one)
	server.attach('t2', two)
	await server.request('go', None)
	await until(lambda: one.notes and two.notes)
	await server.close()
	assert [p['delta'] for _, p in two.notes] == ['hi']
	assert [p['delta'] for _, p in one.notes] == ['yo']


@sync
async def test_global_notifications_reach_their_handler(monkeypatch, tmp_path):
	use_fixture(monkeypatch, tmp_path, [
		{'method': 'account/updated', 'params': {'authMode': 'chatgpt'}},
	])
	server = AppServer(fake_argv)
	seen = []
	server.on_global('account/updated', seen.append)
	await server.ensure()
	await until(lambda: seen)
	await server.close()
	assert seen == [{'authMode': 'chatgpt'}]


@sync
async def test_unknown_server_request_gets_an_error_reply(monkeypatch, tmp_path):
	log = use_fixture(monkeypatch, tmp_path, [
		{'id': 9, 'method': 'item/tool/call', 'params': {'threadId': 'nobody'}},
		{'replay': 'expect_reply', 'id': 9},
	])
	server = AppServer(fake_argv)
	await server.ensure()
	reply = await until(lambda: [m for m in read_log(log) if m.get('id') == 9 and 'method' not in m])
	await server.close()
	assert reply[0]['error']['code'] == -32601


@sync
async def test_sink_failure_gets_an_internal_error_reply(monkeypatch, tmp_path):
	log = use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'go'},
		{'id': '@', 'result': {}},
		{'id': 5, 'method': 'item/commandExecution/requestApproval', 'params': {'threadId': 't1'}},
		{'replay': 'expect_reply', 'id': 5},
	])

	class Broken(Sink):
		async def on_request(self, method, params):
			raise RuntimeError('boom')

	server = AppServer(fake_argv)
	await server.ensure()
	server.attach('t1', Broken())
	await server.request('go', None)
	reply = await until(lambda: [m for m in read_log(log) if m.get('id') == 5 and 'method' not in m])
	await server.close()
	assert reply[0]['error']['code'] == -32603


@sync
async def test_process_exit_fails_every_live_turn(monkeypatch, tmp_path):
	use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'slow'},
		{'replay': 'exit', 'code': 1},
	])
	server = AppServer(fake_argv)
	await server.ensure()
	one, two = Sink(), Sink()
	server.attach('t1', one)
	server.attach('t2', two)
	with pytest.raises(AppServerGone):
		await server.request('slow', None)
	await until(lambda: one.exits and two.exits)
	await asyncio.sleep(0.05)
	assert (one.exits, two.exits) == (1, 1)
	await server.close()


@sync
async def test_request_timeout_kills_the_process(monkeypatch, tmp_path):
	log = use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'slow'},
		{'replay': 'sleep', 'secs': 30},
	])
	server = AppServer(fake_argv, timeout_secs=0.5)
	await server.ensure()
	process = server._process
	with pytest.raises(AppServerGone):
		await server.request('slow', None)
	assert process.returncode is not None
	await server.ensure()
	await until(lambda: len(sent(log, 'initialized')) == 2)
	await server.close()
	assert len(sent(log, 'initialize')) == 2


@sync
async def test_request_without_a_process_is_gone():
	with pytest.raises(AppServerGone):
		await AppServer(fake_argv).request('account/read', {})


@sync
async def test_child_env_has_no_api_keys(monkeypatch, tmp_path):
	monkeypatch.setenv('OPENAI_API_KEY', 'sk-test')
	monkeypatch.setenv('ANTHROPIC_API_KEY', 'sk-test')
	monkeypatch.setenv('CODEX_API_KEY', 'sk-test')
	log = use_fixture(monkeypatch, tmp_path, [])
	server = AppServer(fake_argv)
	await server.ensure()
	env = await until(lambda: [m for m in read_log(log) if 'env_keys' in m])
	await server.close()
	assert 'OPENAI_API_KEY' not in env[0]['env_keys']
	assert 'ANTHROPIC_API_KEY' not in env[0]['env_keys']
	assert 'CODEX_API_KEY' not in env[0]['env_keys']
	assert env[0]['codex_home'] == config.get_config().codex_home


@sync
async def test_stderr_is_not_logged(monkeypatch, tmp_path, caplog):
	caplog.set_level(logging.DEBUG)
	monkeypatch.setenv('FAKE_CODEX_STDERR', 'secret-prompt-text')
	use_fixture(monkeypatch, tmp_path, [{'replay': 'exit', 'code': 3}])
	server = AppServer(fake_argv)
	try:
		await server.ensure()
	except AppServerGone:
		pass
	await asyncio.sleep(0.2)
	await server.close()
	assert 'secret-prompt-text' not in caplog.text


@sync
async def test_ensure_creates_codex_home(monkeypatch, tmp_path, state_dir):
	use_fixture(monkeypatch, tmp_path, [])
	home = state_dir / 'codex-home'
	assert not home.exists()
	server = AppServer(fake_argv)
	await server.ensure()
	await server.close()
	assert home.is_dir() and (home.stat().st_mode & 0o777) == 0o700
	assert (state_dir / 'codex-work').is_dir()


def test_detach_leaves_a_newer_sink_alone():
	server = AppServer(fake_argv)
	old, new = Sink(), Sink()
	server.attach('t1', old)
	server.attach('t1', new)
	server.detach('t1', old)
	assert server._sinks['t1'] is new
	server.detach('t1', new)
	assert 't1' not in server._sinks


@sync
async def test_failed_handshake_kills_the_process(monkeypatch, tmp_path):
	log = use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'initialize'},
		{'id': '@', 'error': {'code': -32603, 'message': 'boom'}},
	])
	server = AppServer(fake_argv)
	with pytest.raises(RpcError):
		await server.ensure()
	with pytest.raises(AppServerGone):
		await server.request('account/read', {})
	use_fixture(monkeypatch, tmp_path, [])
	await server.ensure()
	assert await server.request('account/read', {})
	await server.close()


@sync
async def test_malformed_messages_do_not_stop_the_reader(monkeypatch, tmp_path):
	use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'go'},
		{'id': '@', 'result': {}},
		{'id': [1], 'result': {}},
		{'method': 'item/agentMessage/delta', 'params': {'threadId': ['x'], 'delta': 'bad'}},
		{'method': 'item/agentMessage/delta', 'params': {'threadId': 't1', 'delta': 'ok'}},
	])
	server = AppServer(fake_argv)
	await server.ensure()
	sink = Sink()
	server.attach('t1', sink)
	await server.request('go', None)
	await until(lambda: sink.notes)
	assert server._process.returncode is None
	await server.close()


def test_default_argv_keeps_apps_and_turns_off_other_codex_tools(monkeypatch):
	# ChatGPT apps (codex_apps) stay on: BT has no mail or calendar tools of its own.
	from bt.llm.codex_rpc import default_argv
	argv = default_argv()
	assert argv[1] == 'app-server'
	overrides = [argv[i + 1] for i, a in enumerate(argv) if a == '-c']
	for feature in ('plugins', 'browser_use', 'computer_use', 'image_generation'):
		assert f'features.{feature}=false' in overrides
	assert not any(o.startswith('features.apps=') for o in overrides)


@sync
async def test_requests_wait_out_a_starting_process(monkeypatch, tmp_path):
	# A request during a restart must not reach the new process before initialize.
	log = use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'initialize'},
		{'replay': 'sleep', 'secs': 0.3},
		{'id': '@', 'result': {'userAgent': 'fake'}},
	])
	server = AppServer(fake_argv)
	starting = asyncio.create_task(server.ensure())
	await until(lambda: sent(log, 'initialize'))
	with pytest.raises(AppServerGone):
		await server.request('account/read', {})
	await starting
	assert sent(log, 'account/read') == []
	await server.close()
