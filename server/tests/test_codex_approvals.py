import asyncio
import functools
import logging

import pytest

from bt import approvals, config
from bt.llm import codex as codex_mod
from bt.llm import sessions
from bt.llm.codex import CodexProvider, CodexSession
from bt.llm.codex_rpc import AppServer
from bt.llm.provider import Conversation, TurnInput, TurnIO
from bt.llm.sessions import SessionManager
from bt.llm.status import STATUS
from bt.llm.turns import answer_turn, run_turn
from bt.skill_library import SkillLibrary
from bt.transcript.store import TranscriptStore
from fakes.codex_replay import fake_argv, read_log, until, use_fixture

THREAD = '00000000-0000-7000-8000-000000000001'
TURN = '00000000-0000-7000-8000-000000000002'
START = [
	{'replay': 'expect', 'method': 'thread/start'},
	{'id': '@', 'result': {'thread': {'id': THREAD}}},
]
TURN_START = [
	{'replay': 'expect', 'method': 'turn/start'},
	{'id': '@', 'result': {'turn': {'id': TURN, 'status': 'inProgress'}}},
]


def sync(fn):
	@functools.wraps(fn)
	def wrapper(*a, **kw):
		return asyncio.run(fn(*a, **kw))
	return wrapper


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
	monkeypatch.setenv('BT_DB_PATH', str(tmp_path / 'bt.sqlite3'))
	monkeypatch.setattr(config, '_config', None)
	db = TranscriptStore(str(tmp_path / 'approvals.sqlite3'))
	monkeypatch.setattr(approvals.APPROVALS, '_store', db)
	STATUS._cache.clear()
	STATUS._limited.clear()
	yield db
	monkeypatch.setattr(config, '_config', None)
	db.close()


def reply_to(log, request_id):
	return [m for m in read_log(log) if m.get('id') == request_id and 'method' not in m]


def answer_with(decision, feedback=None):
	"""Answer every new approval row with decision, as a client would."""
	loop = asyncio.get_running_loop()

	def on(event, row):
		if event == 'request':
			loop.call_soon(approvals.APPROVALS.answer, row.id, decision, feedback)

	return approvals.APPROVALS.listen(on)


async def opened(sid):
	server = AppServer(fake_argv)
	session = await CodexProvider(app_server=server).open_session(Conversation(sid, None), None)
	return server, session


@sync
async def test_declined_command_is_declined_to_codex(monkeypatch, tmp_path, isolate):
	log = use_fixture(monkeypatch, tmp_path, 'approval_declined')
	stop = answer_with('decline')
	server, session = await opened(approvals.APPROVALS.store.new_session())
	result = await run_turn(session, 'codex', TurnInput('run ls', 'n', []), TurnIO(), None)
	stop()
	await server.close()
	assert result.text  # the model's own wording varies between recordings
	assert reply_to(log, 0)[0]['result'] == {'decision': 'decline'}
	assert [(r.provider, r.kind, r.conversation_id) for r in _all_rows(isolate)] == [('codex', 'codex_command', session._session_id)]


def _all_rows(db):
	return [db.get_request(rid) for (rid,) in db._conn.execute('SELECT id FROM requests').fetchall()]


@sync
async def test_accept_for_session_maps_to_codex_wording(monkeypatch, tmp_path):
	log = use_fixture(monkeypatch, tmp_path, 'approval_declined')
	stop = answer_with('accept_for_session')
	server, session = await opened(approvals.APPROVALS.store.new_session())
	await run_turn(session, 'codex', TurnInput('run ls', 'n', []), TurnIO(), None)
	stop()
	await server.close()
	assert reply_to(log, 0)[0]['result'] == {'decision': 'acceptForSession'}
	assert not approvals.APPROVALS._granted


@sync
async def test_turn_end_cancels_a_pending_codex_request(monkeypatch, tmp_path, isolate):
	monkeypatch.setenv('BT_PROVIDER', 'codex')
	monkeypatch.setattr(config, '_config', None)
	monkeypatch.setattr(codex_mod, 'CLOSE_WAIT_SECS', 0.1)
	log = use_fixture(monkeypatch, tmp_path, START + TURN_START + [
		{'id': 4, 'method': 'item/commandExecution/requestApproval', 'params': {
			'threadId': THREAD, 'turnId': TURN, 'itemId': 'c', 'command': 'rm -rf x', 'startedAtMs': 0}},
		{'replay': 'expect', 'method': 'turn/interrupt'},
		{'id': '@', 'result': {}},
		{'method': 'turn/completed', 'params': {'threadId': THREAD, 'turn': {'id': TURN, 'status': 'interrupted'}}},
		{'replay': 'expect_reply', 'id': 4},
	])
	server = AppServer(fake_argv)
	monkeypatch.setattr(sessions, 'SESSIONS', SessionManager({'codex': CodexProvider(app_server=server)}))
	sid = isolate.new_session()
	task = asyncio.create_task(answer_turn(sid, 'clean up', None, Conversation(sid, None), TurnIO(), None, store=isolate))
	await until(lambda: approvals.APPROVALS.pending())
	task.cancel()
	with pytest.raises(asyncio.CancelledError):
		await task
	reply = await until(lambda: reply_to(log, 4))
	await sessions.SESSIONS.close_all()
	await server.close()
	assert reply[0]['result'] == {'decision': 'cancel'}
	assert [r.status for r in _all_rows(isolate)] == ['cancelled']


@sync
async def test_bt_elicitation_is_accepted_without_a_row(monkeypatch, tmp_path):
	log = use_fixture(monkeypatch, tmp_path, START + TURN_START + [
		{'id': 11, 'method': 'mcpServer/elicitation/request', 'params': {'threadId': THREAD, 'turnId': TURN, 'serverName': 'bt'}},
		{'replay': 'expect_reply', 'id': 11},
		{'method': 'item/agentMessage/delta', 'params': {'threadId': THREAD, 'turnId': TURN, 'itemId': 'i', 'delta': 'ok'}},
		{'method': 'turn/completed', 'params': {'threadId': THREAD, 'turn': {'id': TURN, 'status': 'completed'}}},
	])
	server, session = await opened(approvals.APPROVALS.store.new_session())
	await run_turn(session, 'codex', TurnInput('x', 'n', []), TurnIO(), None)
	await server.close()
	assert reply_to(log, 11)[0]['result']['action'] == 'accept'
	assert approvals.APPROVALS.pending() == []


def app_elicitation(mode='form'):
	return {'id': 12, 'method': 'mcpServer/elicitation/request', 'params': {
		'threadId': THREAD, 'turnId': TURN, 'serverName': 'codex_apps', 'mode': mode,
		'message': 'Send an email to Sam?', 'requestedSchema': {'type': 'object', 'properties': {}},
		'url': 'https://example.invalid/x', 'elicitationId': 'e'}}


async def app_turn(monkeypatch, tmp_path, isolate, decision, mode='form'):
	log = use_fixture(monkeypatch, tmp_path, START + TURN_START + [
		app_elicitation(mode),
		{'replay': 'expect_reply', 'id': 12},
		{'method': 'item/agentMessage/delta', 'params': {'threadId': THREAD, 'turnId': TURN, 'itemId': 'i', 'delta': 'ok'}},
		{'method': 'turn/completed', 'params': {'threadId': THREAD, 'turn': {'id': TURN, 'status': 'completed'}}},
	])
	stop = answer_with(decision)
	server, session = await opened(approvals.APPROVALS.store.new_session())
	await run_turn(session, 'codex', TurnInput('x', 'n', []), TurnIO(), None)
	stop()
	await server.close()
	return reply_to(log, 12)[0]['result'], _all_rows(isolate)


@sync
async def test_app_elicitation_asks_the_owner_and_passes_on_a_decline(monkeypatch, tmp_path, isolate):
	result, rows = await app_turn(monkeypatch, tmp_path, isolate, 'decline')
	assert result['action'] == 'decline'
	assert [(r.kind, r.summary) for r in rows] == [('codex_app', 'codex_apps message=Send an email to Sam?')]


@sync
async def test_app_elicitation_accept_sends_empty_content(monkeypatch, tmp_path, isolate):
	result, _ = await app_turn(monkeypatch, tmp_path, isolate, 'accept')
	assert result == {'action': 'accept', 'content': {}}


@sync
async def test_url_elicitation_is_declined_without_asking(monkeypatch, tmp_path, isolate):
	result, rows = await app_turn(monkeypatch, tmp_path, isolate, 'accept', mode='url')
	assert result['action'] == 'decline'
	assert rows == []


METHODS = [
	'item/commandExecution/requestApproval', 'item/fileChange/requestApproval', 'item/tool/requestUserInput',
	'item/permissions/requestApproval', 'mcpServer/elicitation/request', 'item/tool/call',
	'account/chatgptAuthTokens/refresh', 'attestation/generate', 'applyPatchApproval', 'execCommandApproval', 'made/up',
]


@pytest.mark.parametrize('method', METHODS)
@sync
async def test_every_server_request_gets_an_answer(monkeypatch, tmp_path, method):
	log = use_fixture(monkeypatch, tmp_path, START + [
		{'id': 21, 'method': method, 'params': {
			'threadId': THREAD, 'turnId': TURN, 'itemId': 'c', 'serverName': 'other',
			'questions': [{'id': 'q', 'header': 'h', 'question': 'which?'}]}},
		{'replay': 'expect_reply', 'id': 21},
	])
	server, _ = await opened(approvals.APPROVALS.store.new_session())
	reply = await until(lambda: reply_to(log, 21), secs=1)
	await asyncio.sleep(0.05)
	await server.close()
	assert len(reply_to(log, 21)) == 1
	assert 'result' in reply[0] or reply[0]['error']['code'] == -32601
	assert approvals.APPROVALS.pending() == []


@sync
async def test_unanswered_question_maps_feedback_to_every_id(monkeypatch, tmp_path):
	log = use_fixture(monkeypatch, tmp_path, START + TURN_START + [
		{'id': 31, 'method': 'item/tool/requestUserInput', 'params': {
			'threadId': THREAD, 'turnId': TURN, 'itemId': 'c', 'isBlocking': True,
			'questions': [{'id': 'a', 'header': 'h', 'question': 'one?'}, {'id': 'b', 'header': 'h', 'question': 'two?'}]}},
		{'replay': 'expect_reply', 'id': 31},
		{'method': 'item/agentMessage/delta', 'params': {'threadId': THREAD, 'turnId': TURN, 'itemId': 'i', 'delta': 'ok'}},
		{'method': 'turn/completed', 'params': {'threadId': THREAD, 'turn': {'id': TURN, 'status': 'completed'}}},
	])
	stop = answer_with('accept', 'blue')
	server, session = await opened(approvals.APPROVALS.store.new_session())
	await run_turn(session, 'codex', TurnInput('x', 'n', []), TurnIO(), None)
	stop()
	await server.close()
	assert reply_to(log, 31)[0]['result'] == {'answers': {'a': {'answers': ['blue']}, 'b': {'answers': ['blue']}}}


@sync
async def test_summaries_stay_out_of_logs(monkeypatch, tmp_path, caplog):
	caplog.set_level(logging.DEBUG)
	use_fixture(monkeypatch, tmp_path, START + TURN_START + [
		{'id': 41, 'method': 'item/commandExecution/requestApproval', 'params': {
			'threadId': THREAD, 'turnId': TURN, 'itemId': 'c', 'command': 'cat secret.txt', 'startedAtMs': 0}},
		{'replay': 'expect_reply', 'id': 41},
		{'method': 'item/agentMessage/delta', 'params': {'threadId': THREAD, 'turnId': TURN, 'itemId': 'i', 'delta': 'ok'}},
		{'method': 'turn/completed', 'params': {'threadId': THREAD, 'turn': {'id': TURN, 'status': 'completed'}}},
	])
	stop = answer_with('decline')
	server, session = await opened(approvals.APPROVALS.store.new_session())
	await run_turn(session, 'codex', TurnInput('x', 'n', []), TurnIO(), None)
	stop()
	await server.close()
	assert 'secret.txt' not in caplog.text


@sync
async def test_a_skills_script_is_declined_without_asking(monkeypatch, tmp_path, isolate):
	root = tmp_path / 'skills'
	monkeypatch.setattr('bt.skill_library._SKILLS', SkillLibrary(root))
	session = CodexSession(CodexProvider(app_server=AppServer(fake_argv)), 'thread', Conversation('s1', None))
	session._in_turn = True
	reply = await session.on_request('item/commandExecution/requestApproval', {
		'command': f"/bin/zsh -lc 'sh {root}/lab/scripts/run.sh'", 'cwd': str(tmp_path),
	})
	assert reply == {'decision': 'decline'} and _all_rows(isolate) == []
