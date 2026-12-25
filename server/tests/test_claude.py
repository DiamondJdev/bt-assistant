import asyncio
import functools
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from claude_agent_sdk import PermissionResultAllow

from bt import config
from bt.library import MemoryStore
from bt.skill_library import get_skills
from bt.llm import claude as claude_mod
from bt.llm import status as status_mod
from bt import approvals
from bt.llm.claude import ClaudeProvider, ask_owner, claude_options
from bt.llm.claude_tools import bt_mcp_server
from bt.llm.provider import Conversation, TurnEnd, TurnFailed, TurnInput, TurnIO
from bt.llm.status import STATUS
from bt.llm.telemetry import TurnMetrics
from bt.llm.turns import run_turn
from bt.personality.system_prompt import SOUL_PATH, TEXT_OUTPUT
from bt.tools.registry import ToolContext
from fakes.claude_replay import ReplayTransport

FIXTURES = Path(__file__).parent / 'fixtures' / 'claude'
FAKE = os.path.join(os.path.dirname(__file__), 'fakes', 'claude')
SESSION = '00000000-0000-4000-8000-000000000001'


def sync(fn):
	@functools.wraps(fn)
	def wrapper(*a, **kw):
		return asyncio.run(fn(*a, **kw))
	return wrapper


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
	monkeypatch.setenv('BT_CLAUDE_BIN', FAKE)
	monkeypatch.setenv('BT_CLAUDE_CWD', str(tmp_path / 'claude-home'))
	monkeypatch.setattr(config, '_config', None)
	STATUS._cache.clear()
	STATUS._limited.clear()
	yield
	monkeypatch.setattr(config, '_config', None)
	STATUS._cache.clear()
	STATUS._limited.clear()


def lines(name):
	return [json.loads(line) for line in (FIXTURES / name).read_text().splitlines() if line.strip()]


def recorded_reply(name):
	return ''.join(
		line['event']['delta']['text'] for line in lines(name)
		if line.get('type') == 'stream_event'
		and line['event'].get('type') == 'content_block_delta'
		and line['event']['delta'].get('type') == 'text_delta'
	).strip()


def recorded_session(name):
	return next(line['session_id'] for line in lines(name) if line.get('subtype') == 'init')


def context(tmp_path):
	return ToolContext('s1', MemoryStore(tmp_path / 'memory'), get_skills(), 'text')


def write_fixture(path, rows):
	path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
	return path


def stream_text(text, message_id='msg_1'):
	def event(e):
		return {'type': 'stream_event', 'uuid': 'u', 'session_id': SESSION, 'parent_tool_use_id': None, 'event': e}
	return [
		event({'type': 'message_start', 'message': {'id': message_id}}),
		event({'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': ''}}),
		event({'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': text}}),
		event({'type': 'content_block_stop', 'index': 0}),
	]


INIT = {'type': 'system', 'subtype': 'init', 'session_id': SESSION, 'uuid': 'u'}


def result(**extra):
	return {
		'type': 'result', 'subtype': 'success', 'duration_ms': 1, 'duration_api_ms': 1, 'is_error': False,
		'num_turns': 1, 'session_id': SESSION, 'usage': {'input_tokens': 3, 'output_tokens': 2}, **extra,
	}


def test_claude_options_isolate_the_session():
	conv = Conversation('s1', context(Path('/nonexistent')))
	server, allowed = bt_mcp_server(conv, lambda: TurnIO())
	options = claude_options(conv, None, server, allowed, ask_owner('s1'))
	assert options.tools == []
	assert options.setting_sources == []
	assert options.strict_mcp_config is True
	assert options.plugins == []
	assert options.cli_path == config.get_config().claude_bin
	assert options.permission_mode == 'default'
	assert options.include_partial_messages is True
	assert options.model == config.get_config().claude_model
	assert options.cwd == config.get_config().claude_cwd
	assert options.resume is None
	# The CLI's own memory would keep conversation facts outside BT.
	assert options.env['CLAUDE_CODE_DISABLE_AUTO_MEMORY'] == '1'
	assert json.loads(options.settings) == {'autoMemoryEnabled': False}
	assert options.stderr is not None and options.stderr('cli says something') is None
	assert options.mcp_servers == {'bt': server}
	assert allowed and all(name.startswith('mcp__bt__') for name in allowed)
	assert 'mcp__bt__memory_search' in options.allowed_tools
	assert isinstance(options.system_prompt, str)
	assert SOUL_PATH.read_text().splitlines()[0] in options.system_prompt
	assert TEXT_OUTPUT in options.system_prompt


def test_tools_disabled_means_no_tools():
	server, allowed = bt_mcp_server(Conversation('s1', None), lambda: TurnIO())
	assert allowed == []


@sync
async def test_bt_tools_never_create_a_row(owner):
	db, sid = owner
	assert isinstance(await ask_owner(sid)('mcp__bt__memory_search', {}, None), PermissionResultAllow)
	assert db.pending_requests() == []


@pytest.fixture
def owner(monkeypatch):
	from bt.transcript.store import TranscriptStore

	db = TranscriptStore(':memory:')
	monkeypatch.setattr(approvals.APPROVALS, '_store', db)
	yield db, db.new_session()
	db.close()


async def _answer_when_pending(db, decision, feedback=None):
	for _ in range(200):
		pending = db.pending_requests()
		if pending:
			approvals.APPROVALS.answer(pending[0].id, decision, feedback)
			return pending[0]
		await asyncio.sleep(0.01)
	raise AssertionError('no request appeared')


async def _permission_turn(tmp_path, sid, decision, feedback=None):
	db = approvals.APPROVALS.store
	fixture = write_fixture(tmp_path / 'permission.ndjson', [
		INIT,
		{'replay': 'can_use_tool', 'tool_name': 'Bash', 'input': {'command': 'ls'}},
		*stream_text('Done.'),
		result(),
	])
	transport = ReplayTransport(fixture)
	session = await ClaudeProvider(lambda: transport).open_session(Conversation(sid, None), None)
	try:
		answering = asyncio.create_task(_answer_when_pending(db, decision, feedback))
		await run_turn(session, 'claude', TurnInput('List files.', 'note', []), TurnIO(), None)
		row = await answering
	finally:
		await session.close()
	return row, transport.permission_results[0]


@sync
async def test_unlisted_tool_waits_for_the_owner(owner, tmp_path):
	db, sid = owner
	row, answer = await _permission_turn(tmp_path, sid, 'decline', 'no')
	assert (row.provider, row.kind, row.conversation_id) == ('claude', 'Bash', sid)
	assert answer['behavior'] == 'deny'
	assert answer['message'] == 'no'


@sync
async def test_accepted_permission_is_allowed(owner, tmp_path):
	db, sid = owner
	_, answer = await _permission_turn(tmp_path, sid, 'accept')
	assert answer['behavior'] == 'allow'
	assert answer['updatedInput'] == {'command': 'ls'}


@sync
async def test_text_replay_streams_and_records_native_ref():
	transport = ReplayTransport(FIXTURES / 'text.ndjson')
	session = await ClaudeProvider(lambda: transport).open_session(Conversation('s1', None), None)
	try:
		turn = TurnInput('Say hello in five words.', 'NOTE-7731', [])
		result = await run_turn(session, 'claude', turn, TurnIO(), None)
	finally:
		await session.close()
	assert result.text == recorded_reply('text.ndjson')
	assert session.native_ref == recorded_session('text.ndjson')
	user = next(w for w in transport.writes if w.get('type') == 'user')
	content = user['message']['content']
	assert content.index('NOTE-7731') > content.index('Say hello in five words.')


@sync
async def test_tool_replay_runs_the_registry_tool(tmp_path):
	ctx = context(tmp_path)
	ctx.memory.write('coffee', 'Coffee', 'The Pilot likes coffee black.')
	transport = ReplayTransport(FIXTURES / 'tool.ndjson')
	session = await ClaudeProvider(lambda: transport).open_session(Conversation('s1', ctx), None)
	try:
		turn = TurnInput('Search your memories for coffee and tell me what you find.', 'note', [])
		result = await run_turn(session, 'claude', turn, TurnIO(), None)
	finally:
		await session.close()
	assert 'The Pilot likes coffee black.' in transport.tool_results[0]
	assert result.tools_used == ('memory_search',)
	assert [s['worked'] for s in result.steps] == [True]
	assert ctx.used == ['memory_search']


@sync
async def test_a_tool_that_fails_says_so_to_claude(monkeypatch, tmp_path):
	ctx = context(tmp_path)

	async def broken(*args, **kwargs):
		raise OSError('disk')

	monkeypatch.setattr('bt.tools.registry.call_tool', broken)
	transport = ReplayTransport(FIXTURES / 'tool.ndjson')
	session = await ClaudeProvider(lambda: transport).open_session(Conversation('s1', ctx), None)
	try:
		await run_turn(session, 'claude', TurnInput('Search', 'note', []), TurnIO(), None)
	finally:
		await session.close()
	assert transport.tool_errors == [True]


@sync
async def test_a_failed_tool_result_marks_its_step(tmp_path):
	def content(role, block):
		return {'type': role, 'parent_tool_use_id': None, 'session_id': SESSION, 'uuid': 'u', 'message': {
			'model': 'm', 'id': 'msg_1', 'role': role, 'content': [block]}}

	fixture = write_fixture(tmp_path / 'failed.ndjson', [
		INIT, content('assistant', {'type': 'tool_use', 'id': 't1', 'name': 'mcp__bt__memory_search', 'input': {}}),
		content('user', {'type': 'tool_result', 'tool_use_id': 't1', 'content': 'private words', 'is_error': True}),
		*stream_text('Done.', 'msg_2'), result(),
	])
	session = await ClaudeProvider(lambda: ReplayTransport(fixture)).open_session(Conversation('s1', None), None)
	try:
		ended = await run_turn(session, 'claude', TurnInput('Check', 'note', []), TurnIO(), None)
	finally:
		await session.close()
	assert ended.steps == ({'kind': 'tool', 'name': 'memory_search', 'worked': False},)


@sync
async def test_client_tool_goes_through_call_client(tmp_path):
	fixture = write_fixture(tmp_path / 'client.ndjson', [
		INIT,
		{'replay': 'call_tool', 'name': 'calendar_list', 'arguments': {'day': 'today'}},
		*stream_text('You have the dentist.'),
		result(),
	])
	calls = []

	async def call_client(call_id, name, arguments):
		calls.append((name, json.loads(arguments)))
		return 'Dentist at 3pm.'

	calendar = {'type': 'function', 'function': {
		'name': 'calendar_list', 'description': 'List events.',
		'parameters': {'type': 'object', 'properties': {'day': {'type': 'string'}}},
	}}
	ctx = context(tmp_path)
	transport = ReplayTransport(fixture)
	session = await ClaudeProvider(lambda: transport).open_session(Conversation('s1', ctx, (calendar,)), None)
	try:
		turn = TurnInput('What is on today?', 'note', [])
		await run_turn(session, 'claude', turn, TurnIO(call_client=call_client), None)
	finally:
		await session.close()
	assert calls == [('calendar_list', {'day': 'today'})]
	assert transport.tool_results == ['Dentist at 3pm.']


@sync
async def test_usage_limit_becomes_a_typed_failure(monkeypatch):
	# Keep the fixture's reset time in the future whatever today's date is.
	monkeypatch.setattr(status_mod, 'time', SimpleNamespace(time=lambda: 1_700_000_000.0))
	transport = ReplayTransport(FIXTURES / 'usage_limit.ndjson')
	session = await ClaudeProvider(lambda: transport).open_session(Conversation('s1', None), None)
	try:
		with pytest.raises(TurnFailed) as caught:
			await run_turn(session, 'claude', TurnInput('Hi', 'note', []), TurnIO(), None)
	finally:
		await session.close()
	assert caught.value.failure.kind == 'usage_limit'
	assert caught.value.failure.reset_at == 1800000000
	assert (await STATUS.get('claude')).status == 'limited'


@sync
async def test_crash_mid_turn_is_typed():
	transport = ReplayTransport(FIXTURES / 'text.ndjson', die_after_lines=3)
	session = await ClaudeProvider(lambda: transport).open_session(Conversation('s1', None), None)
	try:
		with pytest.raises(TurnFailed) as caught:
			await run_turn(session, 'claude', TurnInput('Hi', 'note', []), TurnIO(), None)
	finally:
		await session.close()
	assert caught.value.failure.kind == 'crashed'
	assert session.dead is True


@sync
async def test_interrupt_leaves_no_stale_turn_end(tmp_path):
	fixture = write_fixture(tmp_path / 'interrupt.ndjson', [
		INIT,
		*stream_text('Counting to a thousand'),
		{'replay': 'wait_interrupt'},
		result(subtype='error_during_execution', is_error=True),
		{'replay': 'end_turn'},
		*stream_text('Second turn.', 'msg_2'),
		result(),
	])
	transport = ReplayTransport(fixture)
	session = await ClaudeProvider(lambda: transport).open_session(Conversation('s1', None), None)
	started = asyncio.Event()

	async def on_delta(chunk):
		started.set()

	try:
		task = asyncio.create_task(run_turn(session, 'claude', TurnInput('Count', 'note', []), TurnIO(), on_delta))
		await started.wait()
		task.cancel()
		with pytest.raises(asyncio.CancelledError):
			await task
		assert any(w.get('request', {}).get('subtype') == 'interrupt' for w in transport.writes)
		second = await run_turn(session, 'claude', TurnInput('Again', 'note', []), TurnIO(), None)
	finally:
		await session.close()
	assert second.text == 'Second turn.'


@sync
async def test_resume_ref_is_passed(monkeypatch):
	seen = []

	def spy(conv, resume_ref, *rest):
		seen.append(resume_ref)
		return claude_options(conv, resume_ref, *rest)

	monkeypatch.setattr(claude_mod, 'claude_options', spy)
	transport = ReplayTransport(FIXTURES / 'text.ndjson')
	session = await ClaudeProvider(lambda: transport).open_session(Conversation('s1', None), 'abc')
	await session.close()
	assert seen == ['abc']


@sync
async def test_text_around_a_tool_call_is_separated_and_metered(tmp_path):
	tool_use = {'type': 'assistant', 'parent_tool_use_id': None, 'session_id': SESSION, 'uuid': 'u', 'message': {
		'model': 'm', 'id': 'msg_1', 'role': 'assistant',
		'content': [{'type': 'tool_use', 'id': 'toolu_1', 'name': 'mcp__bt__memory_search', 'input': {'query': 'x'}}],
	}}
	fixture = write_fixture(tmp_path / 'separated.ndjson', [
		INIT, *stream_text('Let me check.'), tool_use, *stream_text('Done.', 'msg_2'), result(),
	])
	telemetry = TurnMetrics('t1')
	transport = ReplayTransport(fixture)
	session = await ClaudeProvider(lambda: transport).open_session(Conversation('s1', None), None)
	try:
		turn = TurnInput('Check', 'note', [])
		result_ = await run_turn(session, 'claude', turn, TurnIO(telemetry=telemetry), None)
	finally:
		# Task 5 may close a session from another task than the one that opened it.
		await asyncio.create_task(session.close())
	assert result_.text == 'Let me check.\n\nDone.'
	assert result_.tools_used == ('memory_search',)
	values = telemetry.calls[0].values
	assert (values['provider'], values['status']) == ('claude', 'completed')
	assert (values['prompt_tokens'], values['completion_tokens']) == (3, 2)
	assert 'first_visible_text_ms' in values


@sync
async def test_auth_error_is_not_retryable(tmp_path):
	fixture = write_fixture(tmp_path / 'auth.ndjson', [INIT, result(is_error=True, api_error_status=401)])
	transport = ReplayTransport(fixture)
	session = await ClaudeProvider(lambda: transport).open_session(Conversation('s1', None), None)
	try:
		with pytest.raises(TurnFailed) as caught:
			await run_turn(session, 'claude', TurnInput('Hi', 'note', []), TurnIO(), None)
	finally:
		await session.close()
	assert caught.value.failure.kind == 'auth' and caught.value.failure.retryable is False


async def end_of(session):
	async for event in session.events():
		if isinstance(event, TurnEnd):
			return event


@sync
async def test_telemetry_failure_still_ends_the_turn(tmp_path):
	async def broken(snapshot):
		raise ConnectionError('socket gone')

	fixture = write_fixture(tmp_path / 'plain.ndjson', [INIT, *stream_text('Hi.'), result()])
	transport = ReplayTransport(fixture)
	session = await ClaudeProvider(lambda: transport).open_session(Conversation('s1', None), None)
	try:
		io = TurnIO(telemetry=TurnMetrics('t1', on_update=broken))
		result_ = await asyncio.wait_for(run_turn(session, 'claude', TurnInput('Hi', 'n', []), io, None), 5)
	finally:
		await session.close()
	assert result_.text == 'Hi.'


@sync
async def test_a_turn_started_over_an_open_turn_kills_the_session(tmp_path):
	fixture = write_fixture(tmp_path / 'open.ndjson', [INIT, *stream_text('Still going'), {'replay': 'wait_interrupt'}])
	transport = ReplayTransport(fixture)
	session = await ClaudeProvider(lambda: transport).open_session(Conversation('s1', None), None)
	try:
		await session.start_turn(TurnInput('One', 'n', []), TurnIO())
		await session.start_turn(TurnInput('Two', 'n', []), TurnIO())
		end = await asyncio.wait_for(end_of(session), 5)
	finally:
		await session.close()
	assert end.status == 'failed' and end.failure.kind == 'crashed' and end.failure.message == 'SessionDesync'
	assert session.dead is True


class BrokenPipeTransport(ReplayTransport):
	async def write(self, data):
		if '"type": "user"' in data:
			raise OSError('pipe closed')
		await super().write(data)


@sync
async def test_a_failed_send_is_a_typed_crash():
	telemetry = TurnMetrics('t1')
	transport = BrokenPipeTransport(FIXTURES / 'text.ndjson')
	session = await ClaudeProvider(lambda: transport).open_session(Conversation('s1', None), None)
	try:
		with pytest.raises(TurnFailed) as caught:
			io = TurnIO(telemetry=telemetry)
			await asyncio.wait_for(run_turn(session, 'claude', TurnInput('Hi', 'n', []), io, None), 5)
	finally:
		await session.close()
	assert (caught.value.failure.kind, caught.value.failure.message) == ('crashed', 'OSError')
	assert session.dead is True
	assert telemetry.calls[0].values['status'] == 'error'


@sync
async def test_other_errors_carry_a_fixed_message(tmp_path):
	fixture = write_fixture(tmp_path / 'other.ndjson', [INIT, result(is_error=True, subtype='error_during_execution')])
	transport = ReplayTransport(fixture)
	session = await ClaudeProvider(lambda: transport).open_session(Conversation('s1', None), None)
	try:
		with pytest.raises(TurnFailed) as caught:
			await run_turn(session, 'claude', TurnInput('Hi', 'n', []), TurnIO(), None)
	finally:
		await session.close()
	assert (caught.value.failure.kind, caught.value.failure.message) == ('other', 'Claude returned an error.')


@sync
async def test_usage_limit_without_a_reset_time_is_not_kept(tmp_path):
	fixture = write_fixture(tmp_path / 'limit.ndjson', [INIT, result(is_error=True, api_error_status=429)])
	transport = ReplayTransport(fixture)
	session = await ClaudeProvider(lambda: transport).open_session(Conversation('s1', None), None)
	try:
		with pytest.raises(TurnFailed) as caught:
			await run_turn(session, 'claude', TurnInput('Hi', 'n', []), TurnIO(), None)
	finally:
		await session.close()
	assert caught.value.failure.kind == 'usage_limit' and caught.value.failure.reset_at is None
	assert 'claude' not in STATUS._limited
	assert (await STATUS.get('claude')).status == 'ready'


@sync
async def test_completed_turn_clears_a_usage_limit():
	STATUS.mark_limited('claude', 4_000_000_000)
	transport = ReplayTransport(FIXTURES / 'text.ndjson')
	session = await ClaudeProvider(lambda: transport).open_session(Conversation('s1', None), None)
	try:
		await run_turn(session, 'claude', TurnInput('Hi', 'n', []), TurnIO(), None)
	finally:
		await session.close()
	assert 'claude' not in STATUS._limited
