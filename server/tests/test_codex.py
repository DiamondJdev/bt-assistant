import asyncio
import functools
import json
import logging

import pytest

from bt import config
from bt.llm import codex as codex_mod
from bt.llm import codex_rpc
from bt.llm import sessions
from bt.llm.codex import CodexProvider, failure_from
from bt.llm.codex_rpc import AppServer
from bt.llm.provider import Conversation, TextDelta, TurnEnd, TurnFailed, TurnInput, TurnIO
from bt.llm.sessions import SessionManager
from bt.llm.status import CODEX_SIGNED_OUT, STATUS
from bt.llm.tokens import TOKENS
from bt.llm.turns import answer_turn, run_turn
from bt.personality.system_prompt import render_system_prompt
from bt.transcript.store import TranscriptStore
from fakes.codex_replay import FAKE_CODEX, FIXTURES, fake_argv, read_log, sent, until, use_fixture

THREAD = '00000000-0000-7000-8000-000000000001'
TURN = '00000000-0000-7000-8000-000000000002'


def sync(fn):
	@functools.wraps(fn)
	def wrapper(*a, **kw):
		return asyncio.run(fn(*a, **kw))
	return wrapper


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
	monkeypatch.setenv('BT_DB_PATH', str(tmp_path / 'bt.sqlite3'))
	monkeypatch.setattr(config, '_config', None)
	STATUS._cache.clear()
	STATUS._limited.clear()
	STATUS.rejected.clear()
	yield
	monkeypatch.setattr(config, '_config', None)
	STATUS._cache.clear()
	STATUS._limited.clear()
	STATUS.rejected.clear()
	TOKENS._by_session.clear()
	TOKENS._by_token.clear()


async def opened(fixture_log_args, sid='s1', ref=None):
	server = AppServer(fake_argv)
	provider = CodexProvider(app_server=server)
	session = await provider.open_session(Conversation(sid, None), ref)
	return server, provider, session


def turn(text='hi', note='NOTE', preamble=None):
	return TurnInput(text, note, [], preamble)


async def collect(session, turn_input):
	await session.start_turn(turn_input, TurnIO())
	events = []
	async for event in session.events():
		events.append(event)
		if isinstance(event, TurnEnd):
			return events


@sync
async def test_text_turn_streams_and_completes(monkeypatch, tmp_path):
	use_fixture(monkeypatch, tmp_path, 'text')
	server, _, session = await opened(None)
	events = await collect(session, turn())
	deltas = [e for e in events if isinstance(e, TextDelta)]
	assert ''.join(d.chunk for d in deltas) == 'ready'
	assert [d.offset for d in deltas] == [0]
	assert events[-1] == TurnEnd('completed')
	assert session.native_ref == THREAD
	await server.close()


@sync
async def test_run_turn_returns_the_text(monkeypatch, tmp_path):
	use_fixture(monkeypatch, tmp_path, 'text')
	server, _, session = await opened(None)
	result = await run_turn(session, 'codex', turn(), TurnIO(), None)
	assert result.text == 'ready'
	await server.close()


@sync
async def test_thread_start_params(monkeypatch, tmp_path):
	log = use_fixture(monkeypatch, tmp_path, 'text')
	server, _, session = await opened(None)
	await server.close()
	params = sent(log, 'thread/start')[0]['params']
	assert params['sandbox'] == 'read-only'
	assert params['approvalPolicy'] == 'untrusted'
	assert params['baseInstructions'] == render_system_prompt(surface='text')
	assert params['cwd'] == config.get_config().codex_cwd
	bt = params['config']['mcp_servers']['bt']
	assert bt['http_headers']['Authorization'] == 'Bearer ' + TOKENS.issue('s1')
	assert bt['url'] == config.get_config().mcp_url
	assert bt['default_tools_approval_mode'] == 'approve'


@sync
async def test_turn_note_goes_on_the_input(monkeypatch, tmp_path):
	log = use_fixture(monkeypatch, tmp_path, 'text')
	server, _, session = await opened(None)
	await collect(session, turn('hello', 'NOTE', 'EARLIER'))
	await server.close()
	params = sent(log, 'turn/start')[0]['params']
	assert params['threadId'] == THREAD
	text = params['input'][0]['text']
	assert text.startswith('EARLIER') and text.endswith('NOTE') and 'hello' in text
	assert params['input'][0]['type'] == 'text'


@sync
async def test_bt_tool_call_becomes_tool_item(monkeypatch, tmp_path):
	use_fixture(monkeypatch, tmp_path, 'tool')
	server, _, session = await opened(None)
	result = await run_turn(session, 'codex', turn(), TurnIO(), None)
	assert result.tools_used == ('memory_search',)
	await server.close()


@pytest.mark.parametrize('status, ok', [('completed', True), ('failed', False)])
@sync
async def test_app_tool_call_becomes_tool_item(monkeypatch, tmp_path, status, ok):
	use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'thread/start'},
		{'id': '@', 'result': {'thread': {'id': THREAD}}},
		{'replay': 'expect', 'method': 'turn/start'},
		{'id': '@', 'result': {'turn': {'id': TURN, 'status': 'inProgress'}}},
		{'method': 'item/completed', 'params': {'threadId': THREAD, 'turnId': TURN, 'item': {
			'type': 'mcpToolCall', 'id': 'c', 'server': 'codex_apps', 'tool': 'google_calendar.search_events', 'status': status}}},
		{'method': 'item/agentMessage/delta', 'params': {'threadId': THREAD, 'turnId': TURN, 'itemId': 'i', 'delta': '2'}},
		{'method': 'turn/completed', 'params': {'threadId': THREAD, 'turn': {'id': TURN, 'status': 'completed'}}},
	])
	server, _, session = await opened(None)
	result = await run_turn(session, 'codex', turn(), TurnIO(), None)
	assert result.steps == ({'kind': 'tool', 'name': 'google_calendar.search_events', 'worked': ok},)
	assert result.tools_used == ('google_calendar.search_events',)
	await server.close()


@sync
async def test_a_window_that_already_reset_does_not_hide_the_new_limit(monkeypatch, tmp_path):
	monkeypatch.setenv('BT_CODEX_BIN', fake_argv()[0])
	use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'thread/start'},
		{'id': '@', 'result': {'thread': {'id': THREAD}}},
		{'replay': 'expect', 'method': 'turn/start'},
		{'id': '@', 'result': {'turn': {'id': TURN, 'status': 'inProgress'}}},
		{'method': 'account/rateLimits/updated', 'params': {'rateLimits': {'primary': {'usedPercent': 100, 'resetsAt': 1_000_000_000}}}},
		{'method': 'turn/completed', 'params': {'threadId': THREAD, 'turn': {
			'id': TURN, 'status': 'failed', 'error': {'message': 'x', 'codexErrorInfo': 'usageLimitExceeded'}}}},
		{'replay': 'expect', 'method': 'account/rateLimits/read'},
		{'id': '@', 'result': {'rateLimits': {'primary': {'usedPercent': 100, 'resetsAt': 4_000_000_000}}}},
	])
	server, _, session = await opened(None)
	monkeypatch.setattr('bt.llm.codex_rpc.APP_SERVER', server)
	with pytest.raises(TurnFailed) as caught:
		await run_turn(session, 'codex', turn(), TurnIO(), None)
	assert caught.value.failure.reset_at == 4_000_000_000
	assert (await STATUS.get('codex')).status == 'limited'
	await server.close()


@sync
async def test_usage_limit_marks_status_limited(monkeypatch, tmp_path):
	monkeypatch.setenv('BT_CODEX_BIN', fake_argv()[0])
	use_fixture(monkeypatch, tmp_path, 'usage_limit')
	server, _, session = await opened(None)
	monkeypatch.setattr('bt.llm.codex_rpc.APP_SERVER', server)
	with pytest.raises(TurnFailed) as caught:
		await run_turn(session, 'codex', turn(), TurnIO(), None)
	assert caught.value.failure.kind == 'usage_limit'
	assert caught.value.failure.reset_at == 1900000000
	assert STATUS._limited['codex'] == 1900000000
	assert (await STATUS.get('codex')).status == 'limited'
	await server.close()


@pytest.mark.parametrize('success', [True, False])
@sync
async def test_only_a_successful_sign_in_clears_the_old_limit(monkeypatch, tmp_path, success):
	use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'go'},
		{'method': 'account/login/completed', 'params': {'loginId': 'l', 'success': success}},
		{'id': '@', 'result': {}},
	])
	server = AppServer(fake_argv)
	provider = CodexProvider(app_server=server)
	provider._merge_limits({'rateLimits': {'secondary': {'usedPercent': 100, 'resetsAt': 4_000_000_000}}})
	STATUS.mark_limited('codex', 4_000_000_000)
	await server.ensure()
	await server.request('go', None)
	assert ('codex' in STATUS._limited) is not success
	# The new account's next limit must not get the old account's reset time.
	assert await provider.reset_at() == (None if success else 4_000_000_000)
	await server.close()


def test_failure_mapping():
	assert failure_from({'codexErrorInfo': 'usageLimitExceeded'}, 5.0).kind == 'usage_limit'
	assert failure_from({'codexErrorInfo': 'rateLimitExceeded'}, None).kind == 'usage_limit'
	limited = failure_from({'codexErrorInfo': {'responseStreamDisconnected': {'httpStatusCode': 429}}}, 7.0)
	assert (limited.kind, limited.reset_at, limited.retryable) == ('usage_limit', 7.0, True)
	auth = failure_from({'codexErrorInfo': 'unauthorized', 'message': 'secret detail'}, None)
	assert (auth.kind, auth.retryable, auth.message) == ('auth', False, codex_mod.AUTH_FAILED)
	other = failure_from({'codexErrorInfo': {'responseStreamDisconnected': {'httpStatusCode': 502}}}, None)
	assert (other.kind, other.message) == ('other', codex_mod.OTHER_ERROR)
	assert failure_from(None, None).kind == 'other'


@sync
async def test_unauthorized_is_auth_failure(monkeypatch, tmp_path):
	use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'thread/start'},
		{'id': '@', 'result': {'thread': {'id': THREAD}}},
		{'replay': 'expect', 'method': 'turn/start'},
		{'id': '@', 'result': {'turn': {'id': TURN, 'status': 'inProgress'}}},
		{'method': 'turn/completed', 'params': {'threadId': THREAD, 'turn': {
			'id': TURN, 'status': 'failed', 'error': {'message': 'x', 'codexErrorInfo': 'unauthorized'}}}},
	])
	server, _, session = await opened(None)
	with pytest.raises(TurnFailed) as caught:
		await run_turn(session, 'codex', turn(), TurnIO(), None)
	assert caught.value.failure.kind == 'auth'
	assert caught.value.failure.retryable is False
	await server.close()


@pytest.mark.parametrize('success', [True, False])
@sync
async def test_a_rejected_sign_in_shows_as_signed_out_until_the_next_one(monkeypatch, tmp_path, success):
	monkeypatch.setenv('BT_CODEX_BIN', FAKE_CODEX)
	use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'thread/start'},
		{'id': '@', 'result': {'thread': {'id': THREAD}}},
		{'replay': 'expect', 'method': 'turn/start'},
		{'id': '@', 'result': {'turn': {'id': TURN, 'status': 'inProgress'}}},
		{'method': 'turn/completed', 'params': {'threadId': THREAD, 'turn': {
			'id': TURN, 'status': 'failed', 'error': {'message': 'x', 'codexErrorInfo': 'unauthorized'}}}},
		{'replay': 'expect', 'method': 'go'},
		{'id': '@', 'result': {}},
		{'method': 'account/login/completed', 'params': {'loginId': 'l', 'success': success}},
		{'replay': 'expect', 'method': 'done'},
		{'id': '@', 'result': {}},
	])
	server, _, session = await opened(None)
	monkeypatch.setattr(codex_rpc, 'APP_SERVER', server)
	assert (await STATUS.get('codex')).status == 'ready'
	with pytest.raises(TurnFailed):
		await run_turn(session, 'codex', turn(), TurnIO(), None)
	# The CLI still has a sign-in on disk, but Codex refused it.
	STATUS.invalidate('codex')
	s = await STATUS.get('codex')
	assert (s.status, s.signed_in, s.account_label, s.message) == ('error', False, None, CODEX_SIGNED_OUT)
	await server.request('go', None)
	await server.request('done', None)  # the notification came before this reply
	assert (await STATUS.get('codex')).signed_in is success
	await server.close()


@sync
async def test_a_turn_older_than_the_sign_in_does_not_reject_it(monkeypatch, tmp_path):
	use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'thread/start'},
		{'id': '@', 'result': {'thread': {'id': THREAD}}},
		{'replay': 'expect', 'method': 'turn/start'},
		{'id': '@', 'result': {'turn': {'id': TURN, 'status': 'inProgress'}}},
		{'method': 'account/login/completed', 'params': {'loginId': 'l', 'success': True}},
		{'method': 'turn/completed', 'params': {'threadId': THREAD, 'turn': {
			'id': TURN, 'status': 'failed', 'error': {'message': 'x', 'codexErrorInfo': 'unauthorized'}}}},
	])
	server, _, session = await opened(None)
	with pytest.raises(TurnFailed) as caught:
		await run_turn(session, 'codex', turn(), TurnIO(), None)
	assert caught.value.failure.kind == 'auth' and 'codex' not in STATUS.rejected
	await server.close()


@pytest.mark.parametrize('rejected_first', [True, False])
@sync
async def test_only_a_turn_started_after_the_rejection_clears_it(monkeypatch, tmp_path, rejected_first):
	use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'thread/start'},
		{'id': '@', 'result': {'thread': {'id': THREAD}}},
		{'replay': 'expect', 'method': 'turn/start'},
		{'id': '@', 'result': {'turn': {'id': TURN, 'status': 'inProgress'}}},
		{'replay': 'expect', 'method': 'go'},
		{'method': 'turn/completed', 'params': {'threadId': THREAD, 'turn': {'id': TURN, 'status': 'completed'}}},
		{'id': '@', 'result': {}},
	])
	server, _, session = await opened(None)
	if rejected_first:
		STATUS.mark_rejected('codex')
	await session.start_turn(turn(), TurnIO())
	STATUS.mark_rejected('codex')
	await server.request('go', None)
	assert ('codex' in STATUS.rejected) is not rejected_first
	await server.close()


@sync
async def test_retry_error_does_not_end_the_turn(monkeypatch, tmp_path):
	use_fixture(monkeypatch, tmp_path, 'retry_then_complete')
	server, _, session = await opened(None)
	result = await run_turn(session, 'codex', turn(), TurnIO(), None)
	assert result.text == 'ok'
	await server.close()


@sync
async def test_deltas_before_turn_start_reply_are_kept(monkeypatch, tmp_path):
	use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'thread/start'},
		{'id': '@', 'result': {'thread': {'id': THREAD}}},
		{'replay': 'expect', 'method': 'turn/start'},
		{'method': 'turn/started', 'params': {'threadId': THREAD, 'turn': {'id': TURN, 'status': 'inProgress'}}},
		{'method': 'item/agentMessage/delta', 'params': {'threadId': THREAD, 'turnId': TURN, 'itemId': 'i', 'delta': 'early '}},
		{'method': 'item/agentMessage/delta', 'params': {'threadId': THREAD, 'turnId': TURN, 'itemId': 'i', 'delta': 'bird'}},
		{'id': '@', 'result': {'turn': {'id': TURN, 'status': 'inProgress'}}},
		{'method': 'turn/completed', 'params': {'threadId': THREAD, 'turn': {'id': TURN, 'status': 'completed'}}},
	])
	server, _, session = await opened(None)
	result = await run_turn(session, 'codex', turn(), TurnIO(), None)
	assert result.text == 'early bird'
	await server.close()


@sync
async def test_a_resumed_threads_old_turn_id_is_not_adopted(monkeypatch, tmp_path):
	# Seen live on 0.175.0: after thread/resume, tokenUsage for the thread's last turn can land
	# between turn/start going out and its reply.
	use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'thread/start'},
		{'id': '@', 'result': {'thread': {'id': THREAD}}},
		{'replay': 'expect', 'method': 'turn/start'},
		{'method': 'thread/tokenUsage/updated', 'params': {'threadId': THREAD, 'turnId': 'old', 'tokenUsage': {}}},
		{'id': '@', 'result': {'turn': {'id': TURN, 'status': 'inProgress'}}},
		{'method': 'turn/started', 'params': {'threadId': THREAD, 'turn': {'id': TURN, 'status': 'inProgress'}}},
		{'method': 'item/agentMessage/delta', 'params': {'threadId': THREAD, 'turnId': TURN, 'itemId': 'i', 'delta': 'fresh'}},
		{'method': 'turn/completed', 'params': {'threadId': THREAD, 'turn': {'id': TURN, 'status': 'completed'}}},
	])
	server, _, session = await opened(None)
	result = await asyncio.wait_for(run_turn(session, 'codex', turn(), TurnIO(), None), 5)
	assert result.text == 'fresh'
	await server.close()


@sync
async def test_usage_for_the_new_turn_before_its_id_is_kept(monkeypatch, tmp_path):
	from bt.llm.telemetry import TurnMetrics
	use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'thread/start'},
		{'id': '@', 'result': {'thread': {'id': THREAD}}},
		{'replay': 'expect', 'method': 'turn/start'},
		{'method': 'thread/tokenUsage/updated', 'params': {'threadId': THREAD, 'turnId': 'old', 'tokenUsage': {'last': {'inputTokens': 1, 'outputTokens': 1}}}},
		{'method': 'thread/tokenUsage/updated', 'params': {'threadId': THREAD, 'turnId': TURN, 'tokenUsage': {'last': {'inputTokens': 7, 'outputTokens': 3}}}},
		{'id': '@', 'result': {'turn': {'id': TURN, 'status': 'inProgress'}}},
		{'method': 'item/agentMessage/delta', 'params': {'threadId': THREAD, 'turnId': TURN, 'itemId': 'i', 'delta': 'ok'}},
		{'method': 'turn/completed', 'params': {'threadId': THREAD, 'turn': {'id': TURN, 'status': 'completed'}}},
	])
	telemetry = TurnMetrics('turn')
	server, _, session = await opened(None)
	await run_turn(session, 'codex', turn(), TurnIO(telemetry=telemetry), None)
	call = telemetry.snapshot()['calls'][0]
	assert (call['prompt_tokens'], call['completion_tokens']) == (7, 3)
	await server.close()


@sync
async def test_other_turn_ids_are_dropped(monkeypatch, tmp_path):
	use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'thread/start'},
		{'id': '@', 'result': {'thread': {'id': THREAD}}},
		{'replay': 'expect', 'method': 'turn/start'},
		{'id': '@', 'result': {'turn': {'id': TURN, 'status': 'inProgress'}}},
		# Once turn/started names the id, anything for another turn is dropped.
		{'method': 'turn/started', 'params': {'threadId': THREAD, 'turn': {'id': TURN, 'status': 'inProgress'}}},
		{'method': 'item/agentMessage/delta', 'params': {'threadId': THREAD, 'turnId': 'old', 'itemId': 'x', 'delta': 'stale'}},
		{'method': 'turn/completed', 'params': {'threadId': THREAD, 'turn': {'id': 'old', 'status': 'completed'}}},
		{'method': 'item/agentMessage/delta', 'params': {'threadId': THREAD, 'turnId': TURN, 'itemId': 'i', 'delta': 'fresh'}},
		{'method': 'turn/completed', 'params': {'threadId': THREAD, 'turn': {'id': TURN, 'status': 'completed'}}},
	])
	server, _, session = await opened(None)
	result = await run_turn(session, 'codex', turn(), TurnIO(), None)
	assert result.text == 'fresh'
	await server.close()


@sync
async def test_close_waits_for_thread_closed(monkeypatch, tmp_path):
	log = use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'thread/start'},
		{'id': '@', 'result': {'thread': {'id': THREAD}}},
		{'replay': 'expect', 'method': 'thread/unsubscribe'},
		{'id': '@', 'result': {'status': 'unsubscribed'}},
		{'replay': 'sleep', 'secs': 0.3},
		{'method': 'thread/closed', 'params': {'threadId': THREAD}},
	])
	server, _, session = await opened(None)
	loop = asyncio.get_running_loop()
	began = loop.time()
	await session.close()
	assert loop.time() - began >= 0.3
	assert THREAD not in server._sinks
	await server.close()


@sync
async def test_close_gives_up_waiting_after_the_cap(monkeypatch, tmp_path):
	monkeypatch.setattr(codex_mod, 'CLOSE_WAIT_SECS', 0.1)
	use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'thread/start'},
		{'id': '@', 'result': {'thread': {'id': THREAD}}},
	])
	server, _, session = await opened(None)
	await asyncio.wait_for(session.close(), 1)
	await server.close()


@sync
async def test_crash_mid_turn_fails_the_turn(monkeypatch, tmp_path):
	use_fixture(monkeypatch, tmp_path, 'crash_mid_turn')
	server, _, session = await opened(None)
	with pytest.raises(TurnFailed) as caught:
		await run_turn(session, 'codex', turn(), TurnIO(), None)
	assert caught.value.failure.kind == 'crashed'
	assert caught.value.output is True
	assert session.dead is True
	await server.close()


@sync
async def test_dead_session_fails_the_next_turn_at_once(monkeypatch, tmp_path):
	use_fixture(monkeypatch, tmp_path, 'crash_mid_turn')
	server, _, session = await opened(None)
	with pytest.raises(TurnFailed):
		await run_turn(session, 'codex', turn(), TurnIO(), None)
	with pytest.raises(TurnFailed) as caught:
		await asyncio.wait_for(run_turn(session, 'codex', turn(), TurnIO(), None), 1)
	assert caught.value.failure.kind == 'crashed'
	await server.close()


@sync
async def test_interrupt_before_turn_id_is_sent_once_known(monkeypatch, tmp_path):
	recorded = [json.loads(line) for line in (FIXTURES / 'interrupt.ndjson').read_text().splitlines()]
	at = recorded.index({'replay': 'expect', 'method': 'turn/start'}) + 1
	log = use_fixture(monkeypatch, tmp_path, [*recorded[:at], {'replay': 'sleep', 'secs': 0.3}, *recorded[at:]])
	server, _, session = await opened(None)
	starting = asyncio.create_task(session.start_turn(turn(), TurnIO()))
	await until(lambda: sent(log, 'turn/start'))
	assert not starting.done()
	await session.interrupt()
	await session.interrupt()
	await starting
	events = []
	async for event in session.events():
		events.append(event)
		if isinstance(event, TurnEnd):
			break
	assert events[-1] == TurnEnd('interrupted')
	await asyncio.sleep(0.1)
	interrupts = sent(log, 'turn/interrupt')
	assert len(interrupts) == 1
	assert interrupts[0]['params'] == {'threadId': THREAD, 'turnId': TURN}
	await server.close()


@sync
async def test_resume_sends_a_fresh_token(monkeypatch, tmp_path):
	log = use_fixture(monkeypatch, tmp_path, 'resume')
	server = AppServer(fake_argv)
	manager = SessionManager({'codex': CodexProvider(app_server=server)})
	db = TranscriptStore(':memory:')
	sid = db.new_session()
	conv = Conversation(sid, None)
	session, fresh, _ = await manager.acquire(conv, 'codex', store=db)
	assert fresh
	await run_turn(session, 'codex', turn(), TurnIO(), None)
	db.set_native_ref(sid, 'codex', session.native_ref)
	first = TOKENS.issue(sid)
	await manager.discard(sid, forget_ref=False, store=db)
	session, _, resumed = await manager.acquire(conv, 'codex', store=db)
	assert resumed
	result = await run_turn(session, 'codex', turn(), TurnIO(), None)
	assert result.tools_used == ('memory_search',)
	resume = sent(log, 'thread/resume')[0]['params']
	header = resume['config']['mcp_servers']['bt']['http_headers']['Authorization']
	assert header == 'Bearer ' + TOKENS.issue(sid)
	assert header != 'Bearer ' + first
	assert resume['threadId'] == THREAD and resume['excludeTurns'] is True
	await server.close()


@sync
async def test_archived_thread_is_unarchived_and_resumed(monkeypatch, tmp_path):
	log = use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'thread/resume'},
		{'id': '@', 'error': {'code': -32600, 'message': 'thread is archived'}},
		{'replay': 'expect', 'method': 'thread/unarchive'},
		{'id': '@', 'result': {}},
		{'replay': 'expect', 'method': 'thread/resume'},
		{'id': '@', 'result': {'thread': {'id': THREAD}}},
	])
	server, _, session = await opened(None, ref=THREAD)
	await server.close()
	methods = [m['method'] for m in read_log(log) if m.get('method', '').startswith('thread/')]
	assert methods == ['thread/resume', 'thread/unarchive', 'thread/resume']
	assert session.native_ref == THREAD


@sync
async def test_unresumable_thread_starts_fresh(monkeypatch, tmp_path):
	monkeypatch.setenv('BT_PROVIDER', 'codex')
	monkeypatch.setattr(config, '_config', None)
	monkeypatch.setattr(codex_mod, 'CLOSE_WAIT_SECS', 0.1)
	log = use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'thread/resume'},
		{'id': '@', 'error': {'code': -32600, 'message': 'no rollout found'}},
		{'replay': 'expect', 'method': 'thread/start'},
		{'id': '@', 'result': {'thread': {'id': THREAD}}},
		{'replay': 'expect', 'method': 'turn/start'},
		{'id': '@', 'result': {'turn': {'id': TURN, 'status': 'inProgress'}}},
		{'method': 'item/agentMessage/delta', 'params': {'threadId': THREAD, 'turnId': TURN, 'itemId': 'i', 'delta': 'hi'}},
		{'method': 'turn/completed', 'params': {'threadId': THREAD, 'turn': {'id': TURN, 'status': 'completed'}}},
	])
	server = AppServer(fake_argv)
	monkeypatch.setattr(sessions, 'SESSIONS', SessionManager({'codex': CodexProvider(app_server=server)}))
	db = TranscriptStore(':memory:')
	sid = db.new_session()
	db.add_turn(sid, 'user', 'remember the plums', input_mode='text')
	db.add_turn(sid, 'assistant', 'noted', input_mode='text')
	db.set_native_ref(sid, 'codex', 'gone-thread')
	result = await answer_turn(sid, 'what did I say?', None, Conversation(sid, None), TurnIO(), None, store=db)
	await sessions.SESSIONS.close_all()
	await server.close()
	assert result.text == 'hi'
	assert db.native_ref(sid, 'codex') == THREAD
	assert sent(log, 'thread/start')
	text = sent(log, 'turn/start')[0]['params']['input'][0]['text']
	assert 'remember the plums' in text.split('what did I say?')[0]


@sync
async def test_no_message_text_in_logs(monkeypatch, tmp_path, caplog):
	caplog.set_level(logging.DEBUG)
	use_fixture(monkeypatch, tmp_path, 'text')
	server, _, session = await opened(None)
	await run_turn(session, 'codex', turn('a private prompt'), TurnIO(), None)
	await server.close()
	assert 'a private prompt' not in caplog.text
	assert 'ready' not in caplog.text
