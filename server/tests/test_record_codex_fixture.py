import asyncio
import importlib.util
import json
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from bt.approvals import APPROVALS
from bt.llm import turns
from bt.llm.provider import Failure, TurnFailed

SCRIPT = Path(__file__).resolve().parent.parent / 'scripts' / 'record_codex_fixture.py'
spec = importlib.util.spec_from_file_location('record_codex_fixture', SCRIPT)
recorder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recorder)


def test_fixture_keeps_protocol_and_scrubs_private_values():
	tapped = [
		('out', {'id': 1, 'method': 'initialize', 'params': {}}),
		('in', {'id': 1, 'result': {'userAgent': 'codex/0.175.0 (Mac)', 'codexHome': '/Users/me/codex-home'}}),
		('out', {'id': 2, 'method': 'thread/start', 'params': {'config': {'mcp_servers': {'bt': {'http_headers': {'Authorization': 'Bearer tok'}}}}}}),
		('in', {'id': 2, 'result': {'thread': {'id': 'real-thread', 'preview': 'hello', 'path': '/Users/me/x'}, 'model': 'gpt-5'}}),
		('in', {'method': 'item/completed', 'params': {'threadId': 'real-thread', 'item': {'type': 'userMessage', 'id': 'u', 'content': 'NOTE'}}}),
		('in', {'method': 'item/completed', 'params': {'threadId': 'real-thread', 'turnId': 'real-turn', 'item': {
			'type': 'mcpToolCall', 'id': 'call', 'server': 'bt', 'tool': 'memory_search', 'status': 'completed', 'result': 'plums'}}}),
		('in', {'id': 7, 'method': 'item/commandExecution/requestApproval', 'params': {'threadId': 'real-thread', 'command': 'ls', 'cwd': '/Users/me'}}),
		('out', {'id': 7, 'result': {'decision': 'decline'}}),
		('in', {'method': 'account/updated', 'params': {'email': 'me@example.com'}}),
		('in', {'method': 'turn/completed', 'params': {'threadId': 'real-thread', 'turn': {'id': 'real-turn', 'status': 'completed'}}}),
	]
	lines = recorder.to_fixture(tapped)
	text = json.dumps(lines)
	for secret in ('Bearer tok', '/Users/me', 'me@example.com', 'NOTE', 'real-thread', 'real-turn', 'plums', 'codex/0.175.0', '"ls"'):
		assert secret not in text
	thread = '00000000-0000-7000-8000-000000000001'
	assert lines[0] == {'replay': 'expect', 'method': 'thread/start'}
	assert lines[1] == {'id': '@', 'result': {'thread': {'id': thread}, 'model': 'gpt-5'}}
	assert lines[2]['params']['item'] == {'type': 'mcpToolCall', 'id': '00000000-0000-7000-8000-000000000003', 'server': 'bt', 'tool': 'memory_search', 'status': 'completed'}
	assert lines[3]['id'] == 7 and lines[3]['params']['cwd'] == '<scrubbed>'
	assert lines[4] == {'replay': 'expect_reply', 'id': 7}
	assert lines[5]['params']['turn']['id'] == lines[2]['params']['turnId']
	assert len(lines) == 6


def test_any_uuid_is_replaced_whatever_its_key():
	real = '01a26141-af3e-73d2-b61d-a63627c734a2'
	tapped = [
		('out', {'id': 1, 'method': 'turn/start', 'params': {}}),
		('in', {'id': 1, 'result': {'turn': {'id': 'real-turn', 'rootTurnId': real, 'status': 'inProgress'}}}),
	]
	text = json.dumps(recorder.to_fixture(tapped))
	assert real not in text
	assert '00000000-0000-7000-8000-' in text


@pytest.mark.parametrize('scenario', ['text', 'interrupt'])
def test_a_turn_that_fails_ends_the_recording(monkeypatch, scenario):
	@asynccontextmanager
	async def serving(tap):
		yield

	async def fails(*args):
		raise TurnFailed(Failure('auth', 'no', False))
	monkeypatch.setattr(recorder, 'serving', serving)
	monkeypatch.setattr(turns, 'answer_turn', fails)
	monkeypatch.setattr(APPROVALS, 'listen', lambda fn: None)  # it would answer other tests' requests
	with pytest.raises(TurnFailed):  # so main() writes nothing
		asyncio.run(asyncio.wait_for(recorder.record(scenario), 2))
