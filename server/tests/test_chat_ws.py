import asyncio
import json
import threading
import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from bt.gateway import chat_ws, gateway
from bt.llm.sessions import SESSIONS
from bt.llm.provider import Failure, TextDelta, ToolItem, TurnEnd
from bt.tools.registry import ToolFailure
from bt.transcript.store import TranscriptStore
from bt.llm import status as status_mod
from bt.llm.status import STATUS, ProviderStatus
from fakes.provider import FakeProvider


@pytest.fixture
def client(monkeypatch):
    db = TranscriptStore(':memory:')
    monkeypatch.setattr(gateway, 'store', db)
    monkeypatch.setattr(chat_ws, 'store', db)

    async def claude_ready(binary):
        return ProviderStatus('claude', True, '2.0.0', True, 'max', 'ready')
    monkeypatch.setattr(status_mod, 'claude_status', claude_ready)

    async def codex_ready(binary, server=None):
        return ProviderStatus('codex', True, '0.175.0', True, 'plus', 'ready')
    monkeypatch.setattr(status_mod, 'codex_status', codex_ready)
    STATUS._cache.clear()
    with TestClient(gateway.app, base_url='https://testserver') as c:
        yield c
    STATUS._limited.clear()
    STATUS._shown.clear()
    for timer in STATUS._timers.values():
        timer.cancel()
    STATUS._timers.clear()


def _install(monkeypatch, *script, codex=()):
    """Serve each turn from the next script entry; returns the FakeProvider. `codex` serves fallbacks."""
    provider = FakeProvider(script, key='claude')
    monkeypatch.setitem(SESSIONS._providers, 'claude', provider)
    monkeypatch.setitem(SESSIONS._providers, 'codex', FakeProvider(list(codex), key='codex'))
    return provider


def _reply(text, *tools):
    return [TextDelta('m1', 0, text), *map(ToolItem, tools), TurnEnd('completed')]


async def _hello(turn, io):
    yield TextDelta('m1', 0, 'Hel')
    yield TextDelta('m1', 3, 'lo')
    yield TurnEnd('completed')


def _roles(client, sid):
    return [t['role'] for t in client.get('/history', params={'session_id': sid}).json()]


def test_new_socket_announces_a_session_and_streams_a_turn(client, monkeypatch):
    _install(monkeypatch, _hello)
    with client.websocket_connect('/chat/ws') as ws:
        session = ws.receive_json()
        assert session['type'] == 'session'
        assert isinstance(session['providers'], list) and session['providers'][0]['key'] == 'claude'
        sid = session['session_id']
        ws.send_json({'type': 'message', 'text': 'Hi'})
        assert ws.receive_json() == {'type': 'delta', 'text': 'Hel'}
        assert ws.receive_json() == {'type': 'delta', 'text': 'lo'}
        done = ws.receive_json()
    assert done == {'type': 'done', 'text': 'Hello', 'compute': 'claude', 'provider': 'claude', 'fallback_from': None, 'tools_used': []}
    assert _roles(client, sid) == ['user', 'bt']


def test_opt_in_diagnostics_correlate_done_and_live_metrics(client, monkeypatch):
    turn_id = '7533469b-893b-4c9b-9666-e25698b2714b'
    async def fake(turn, io):
        await io.telemetry.publish()
        yield TextDelta('m1', 0, 'Hello')
        yield TurnEnd('completed')
    _install(monkeypatch, fake)
    with client.websocket_connect('/chat/ws') as ws:
        ws.receive_json()
        ws.send_json({'type': 'message', 'text': 'Hi', 'diagnostics': True, 'turn_id': turn_id.upper()})
        live = ws.receive_json()
        assert live['type'] == 'metrics'
        done = _done(ws)
    assert live['type'] == 'metrics' and live['turn_id'] == turn_id
    assert done['turn_id'] == turn_id
    assert done['metrics']['history_turns'] == 1
    assert done['metrics']['context_chars'] == 0
    assert done['metrics']['calls'] == []


def test_diagnostics_generate_id_and_correlate_private_errors(client, monkeypatch, caplog):
    async def fake(turn, io):
        raise RuntimeError('secret prompt and credential')
        yield
    _install(monkeypatch, fake)
    with client.websocket_connect('/chat/ws') as ws:
        ws.receive_json()
        ws.send_json({'type': 'message', 'text': 'Hi', 'diagnostics': True})
        error = _next(ws, 'error')
    from uuid import UUID
    assert UUID(error['turn_id'])
    assert error['metrics']['status'] == 'error'
    assert error['turn_id'] in caplog.text
    assert 'secret prompt and credential' not in caplog.text


@pytest.mark.parametrize('turn_id', ['x' * 100, 'not-a-uuid', 123])
def test_invalid_turn_ids_are_rejected(client, monkeypatch, turn_id):
    _install(monkeypatch, _hello)
    with client.websocket_connect('/chat/ws') as ws:
        ws.receive_json()
        ws.send_json({'type': 'message', 'text': 'Hi', 'turn_id': turn_id})
        assert ws.receive_json()['type'] == 'error'


def test_existing_session_is_continued(client, monkeypatch):
    _install(monkeypatch, _hello)
    sid = client.post('/sessions').json()['session_id']
    with client.websocket_connect(f'/chat/ws?session_id={sid}') as ws:
        frame = ws.receive_json()
        assert (frame['type'], frame['session_id']) == ('session', sid)


def test_context_is_stored_and_reaches_the_turn_note(client, monkeypatch):
    provider = _install(monkeypatch, _reply('Ready.'))
    with client.websocket_connect('/chat/ws') as ws:
        sid = ws.receive_json()['session_id']
        ws.send_json({'type': 'message', 'text': 'Start', 'context': 'Pomodoro idle'})
        assert _done(ws)['type'] == 'done'
    history = client.get('/history', params={'session_id': sid}).json()
    assert 'App context: Pomodoro idle' in provider.turns[0].note and history[0]['context'] == 'Pomodoro idle'
    assert history[1]['context'] is None


def test_unknown_session_is_reported_and_closed(client):
    with client.websocket_connect('/chat/ws?session_id=missing') as ws:
        assert ws.receive_json() == {'type': 'error', 'message': 'Conversation not found'}
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 1008


def test_busy_conversation_reports_and_socket_stays_usable(client, monkeypatch):
    _install(monkeypatch, _hello)
    with client.websocket_connect('/chat/ws') as ws:
        sid = ws.receive_json()['session_id']
        with gateway.store.conversation(sid):
            ws.send_json({'type': 'message', 'text': 'Hi'})
            assert ws.receive_json() == {
                'type': 'error',
                'message': 'Conversation is busy. Disconnect voice or wait for the current reply.',
            }
        ws.send_json({'type': 'message', 'text': 'Hi'})
        frames = [ws.receive_json() for _ in range(3)]
    assert frames[-1]['type'] == 'done'
    assert _roles(client, sid) == ['user', 'bt']


def test_phone_post_during_socket_turn_gets_409(client, monkeypatch):
    release = threading.Event()
    async def slow(turn, io):
        yield TextDelta('m1', 0, 'Thinking')
        await asyncio.to_thread(release.wait, 5)
        yield TurnEnd('completed')
    _install(monkeypatch, slow, _reply('Done.'))
    with client.websocket_connect('/chat/ws') as ws:
        sid = ws.receive_json()['session_id']
        ws.send_json({'type': 'message', 'text': 'Hi'})
        assert ws.receive_json() == {'type': 'delta', 'text': 'Thinking'}
        ws.send_json({'type': 'message', 'text': 'Again'})
        assert ws.receive_json() == {'type': 'error', 'message': 'Wait for the current reply.'}
        assert client.post('/chat', json={'text': 'from phone', 'session_id': sid}).status_code == 409
        release.set()
        assert ws.receive_json()['text'] == 'Thinking'
        ws.send_json({'type': 'message', 'text': 'Next'})
        frames = [ws.receive_json() for _ in range(2)]
    assert frames[-1] == {'type': 'done', 'text': 'Done.', 'compute': 'claude', 'provider': 'claude', 'fallback_from': None, 'tools_used': []}


def test_bad_frames_and_blank_text_return_errors(client, monkeypatch):
    _install(monkeypatch, _hello)
    with client.websocket_connect('/chat/ws') as ws:
        ws.receive_json()
        ws.send_text('not json')
        assert ws.receive_json() == {'type': 'error', 'message': 'Unrecognized message.'}
        ws.send_json({'type': 'nope'})
        assert ws.receive_json() == {'type': 'error', 'message': 'Unrecognized message.'}
        ws.send_json({'text': 'no type'})
        assert ws.receive_json() == {'type': 'error', 'message': 'Unrecognized message.'}
        ws.send_bytes(b'binary')
        assert ws.receive_json() == {'type': 'error', 'message': 'Unrecognized message.'}
        ws.send_json({'type': 'message', 'text': '   '})
        assert ws.receive_json() == {'type': 'error', 'message': 'Enter a message'}
        ws.send_json({'type': 'message', 'text': 'Hi', 'context': 'x' * 4001})
        assert ws.receive_json() == {'type': 'error', 'message': 'Context is too long.'}
        ws.send_json({'type': 'message', 'text': 'Hi', 'context': 'x' * 4000})
        assert [ws.receive_json()['type'] for _ in range(3)] == ['delta', 'delta', 'done']


def test_failed_turn_reports_and_stores_no_reply(client, monkeypatch):
    async def fail(turn, io):
        raise RuntimeError('sensitive provider detail')
        yield
    _install(monkeypatch, fail, codex=[fail])
    with client.websocket_connect('/chat/ws') as ws:
        sid = ws.receive_json()['session_id']
        ws.send_json({'type': 'message', 'text': 'Hi'})
        error = _next(ws, 'error')
    assert error['message'] == 'Claude and Codex are both unavailable.'
    assert [f['message'] for f in error['failures']] == ['Claude failed.', 'Codex failed.']
    assert _roles(client, sid) == ['user']


def test_usage_limit_is_reported_with_reset_time(client, monkeypatch):
    reset = time.time() + 3600
    limit = [TurnEnd('failed', Failure('usage_limit', 'limit', True, reset))]
    _install(monkeypatch, limit, codex=[limit])
    with client.websocket_connect('/chat/ws') as ws:
        ws.receive_json()
        ws.send_json({'type': 'message', 'text': 'Hi'})
        error = _next(ws, 'error')
    assert error['failures'][0]['reset_at'] == reset
    assert error['failures'][0]['message'] == "Claude's usage limit was reached."


def test_usage_limit_without_reset_time_has_a_plain_message(client, monkeypatch):
    limit = [TurnEnd('failed', Failure('usage_limit', 'limit', True, None))]
    _install(monkeypatch, limit, codex=[limit])
    with client.websocket_connect('/chat/ws') as ws:
        ws.receive_json()
        ws.send_json({'type': 'message', 'text': 'Hi'})
        claude = _next(ws, 'error')['failures'][0]
    assert claude == {'provider': 'claude', 'kind': 'usage_limit', 'message': "Claude's usage limit was reached."}


def test_signed_out_is_reported(client, monkeypatch):
    signed_out = [TurnEnd('failed', Failure('auth', 'auth', False))]
    _install(monkeypatch, signed_out, signed_out, codex=[signed_out, signed_out])
    with client.websocket_connect('/chat/ws') as ws:
        ws.receive_json()
        ws.send_json({'type': 'message', 'text': 'Hi'})
        assert _next(ws, 'error')['failures'][0]['message'] == 'Claude is signed out. Run claude auth login on the server.'
    response = client.post('/chat', json={'text': 'hi'})
    assert response.status_code == 502
    assert response.json()['detail']['failures'][0]['message'] == 'Claude is signed out. Run claude auth login on the server.'


def test_hello_rejects_bad_and_colliding_tool_names(client, monkeypatch):
    provider = _install(monkeypatch, _reply('Hi.'))
    tool = {'description': 'List events', 'parameters': {'type': 'object', 'properties': {}}}
    with client.websocket_connect('/chat/ws') as ws:
        ws.receive_json()
        for tools in (
            [{**tool, 'name': 'calendar.list'}],
            [{**tool, 'name': 'memory_search'}],
            [{**tool, 'name': 'a'}, {**tool, 'name': 'a'}],
            'not a list',
        ):
            ws.send_json({'type': 'hello', 'tools': tools})
            error = ws.receive_json()
            assert error['type'] == 'error' and error['message'].startswith('Tools were rejected: ')
        ws.send_json({'type': 'message', 'text': 'Hi'})
        assert [ws.receive_json()['type'] for _ in range(2)] == ['delta', 'done']
        ws.send_json({'type': 'hello', 'tools': [{**tool, 'name': 'late'}]})
        assert ws.receive_json()['message'].startswith('Tools were rejected: ')
    assert [c.client_tools for c in provider.conversations] == [()]


def test_hello_tools_reach_the_session(client, monkeypatch):
    provider = _install(monkeypatch, _reply('Hi.'))
    tool = {'name': 'calendar_list_events', 'description': 'List events', 'parameters': {'type': 'object'}}
    with client.websocket_connect('/chat/ws') as ws:
        ws.receive_json()
        ws.send_json({'type': 'hello', 'tools': [tool]})
        ws.send_json({'type': 'message', 'text': 'Hi'})
        assert [ws.receive_json()['type'] for _ in range(2)] == ['delta', 'done']
    conv = provider.conversations[0]
    assert (conv.client_tools, conv.ctx is not None) == (({'type': 'function', 'function': tool},), True)


TOOL = {'name': 'calendar_list_events', 'description': 'List events', 'parameters': {'type': 'object'}}


def _tool_turn(monkeypatch, raw='{"day": "today"}'):
    async def fake(turn, io):
        content = await io.call_client('c1', 'calendar_list_events', raw)
        yield ToolItem('calendar_list_events')
        yield TextDelta('m1', 0, content)
        yield TurnEnd('completed')
    _install(monkeypatch, fake, fake)


def _done(ws):
    """The next done frame, skipping the reply's delta."""
    frame = ws.receive_json()
    return ws.receive_json() if frame['type'] == 'delta' else frame


def _start(ws):
    ws.receive_json()
    ws.send_json({'type': 'hello', 'tools': [TOOL]})
    ws.send_json({'type': 'message', 'text': 'What is on today?'})


def test_client_tool_round_trip(client, monkeypatch):
    _tool_turn(monkeypatch)
    with client.websocket_connect('/chat/ws') as ws:
        _start(ws)
        tool_call = ws.receive_json()
        assert tool_call == {'type': 'tool_call', 'id': 'c1', 'name': 'calendar_list_events', 'args': {'day': 'today'}}
        ws.send_json({'type': 'tool_result', 'id': 'c1', 'ok': True, 'content': 'No events'})
        done = _done(ws)
    assert done['text'] == 'No events'
    assert done['tools_used'] == ['calendar_list_events']


def test_invalid_tool_arguments_reach_the_client_as_an_empty_object(client, monkeypatch):
    _tool_turn(monkeypatch, raw='{not json')
    with client.websocket_connect('/chat/ws') as ws:
        _start(ws)
        assert ws.receive_json()['args'] == {}
        ws.send_json({'type': 'tool_result', 'id': 'c1', 'ok': True, 'content': 'ok'})
        assert _done(ws)['type'] == 'done'


def test_failed_client_tool_is_reported_to_the_model(client, monkeypatch):
    _tool_turn(monkeypatch)
    with client.websocket_connect('/chat/ws') as ws:
        _start(ws)
        ws.receive_json()
        ws.send_json({'type': 'tool_result', 'id': 'c1', 'ok': False, 'content': 'Calendar access is off'})
        done = _done(ws)
    assert done['text'] == 'calendar_list_events failed: Calendar access is off'


def test_a_client_tool_that_fails_is_a_failure(client, monkeypatch):
    seen = []

    async def fake(turn, io):
        seen.append(await io.call_client('c1', 'calendar_list_events', '{}'))
        yield TextDelta('m1', 0, 'Sorry')
        yield TurnEnd('completed')
    _install(monkeypatch, fake)
    with client.websocket_connect('/chat/ws') as ws:
        _start(ws)
        ws.receive_json()
        ws.send_json({'type': 'tool_result', 'id': 'c1', 'ok': False, 'content': 'Calendar access is off'})
        _done(ws)
    assert isinstance(seen[0], ToolFailure)


def test_unanswered_client_tool_times_out(client, monkeypatch):
    monkeypatch.setattr(chat_ws, 'CLIENT_TOOL_TIMEOUT_SECS', 0.05)
    _tool_turn(monkeypatch)
    with client.websocket_connect('/chat/ws') as ws:
        _start(ws)
        assert ws.receive_json()['type'] == 'tool_call'
        assert ws.receive_json() == {'type': 'tool_cancelled', 'id': 'c1'}
        done = _done(ws)
        ws.send_json({'type': 'tool_approval', 'id': 'c1'})
        assert ws.receive_json() == {'type': 'tool_cancelled', 'id': 'c1'}
        ws.send_json({'type': 'tool_result', 'id': 'c1', 'ok': True, 'content': 'too late'})
        ws.send_json({'type': 'message', 'text': 'still there?'})
        assert ws.receive_json()['type'] == 'tool_call'
    assert done['text'] == 'The app did not answer calendar_list_events in time.'


def test_live_client_tool_approval_is_acknowledged(client, monkeypatch):
    _tool_turn(monkeypatch)
    with client.websocket_connect('/chat/ws') as ws:
        _start(ws)
        assert ws.receive_json()['type'] == 'tool_call'
        ws.send_json({'type': 'tool_approval', 'id': 'other'})
        assert ws.receive_json() == {'type': 'tool_cancelled', 'id': 'other'}
        ws.send_json({'type': 'tool_approval', 'id': 'c1'})
        assert ws.receive_json() == {'type': 'tool_approved', 'id': 'c1'}
        ws.send_json({'type': 'tool_result', 'id': 'c1', 'ok': True, 'content': 'Approved'})
        assert _done(ws)['text'] == 'Approved'


def test_approved_tool_survives_original_deadline_during_acknowledgement(monkeypatch):
    monkeypatch.setattr(chat_ws, 'CLIENT_TOOL_TIMEOUT_SECS', 0.01)
    monkeypatch.setattr(chat_ws, 'CLIENT_TOOL_EXECUTION_TIMEOUT_SECS', 1.0, raising=False)

    async def scenario():
        frames = asyncio.Queue()

        class Socket:
            async def send_json(self, frame):
                await frames.put(frame)
                if frame['type'] == 'tool_approved':
                    await asyncio.sleep(0.05)

        connection = chat_ws._Connection(Socket(), 'test')
        task = asyncio.create_task(connection.call_client('c1', 'calendar_add_event', '{}'))
        try:
            assert (await frames.get())['type'] == 'tool_call'
            await connection.on_frame(json.dumps({'type': 'tool_approval', 'id': 'c1'}))
            assert await frames.get() == {'type': 'tool_approved', 'id': 'c1'}
            await connection.on_frame(json.dumps({
                'type': 'tool_result', 'id': 'c1', 'ok': True, 'content': 'Saved',
            }))
            assert await task == 'Saved'
            assert frames.empty()
            assert not connection.pending
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


@pytest.mark.parametrize('complete', [True, False])
def test_duplicate_approval_preserves_execution_deadline(monkeypatch, complete):
    monkeypatch.setattr(chat_ws, 'CLIENT_TOOL_EXECUTION_TIMEOUT_SECS', 0.05)

    async def scenario():
        frames = []

        class Socket:
            async def send_json(self, frame):
                frames.append(frame)

        connection = chat_ws._Connection(Socket(), 'test')
        task = asyncio.create_task(connection.call_client('c1', 'calendar_add_event', '{}'))
        try:
            await asyncio.sleep(0)
            approval = json.dumps({'type': 'tool_approval', 'id': 'c1'})
            await connection.on_frame(approval)
            pending = connection.pending['c1']
            deadline = pending.deadline.when()
            await connection.on_frame(approval)
            assert connection.pending['c1'] is pending
            assert pending.deadline.when() == deadline
            assert frames[-2:] == [{'type': 'tool_approved', 'id': 'c1'}] * 2
            if complete:
                await connection.on_frame(json.dumps({
                    'type': 'tool_result', 'id': 'c1', 'ok': True, 'content': 'Saved',
                }))
                assert await task == 'Saved'
            else:
                assert await task == 'The app did not answer calendar_add_event in time.'
                assert frames[-1] == {'type': 'tool_cancelled', 'id': 'c1'}
                await connection.on_frame(approval)
                assert frames[-1] == {'type': 'tool_cancelled', 'id': 'c1'}
            assert not connection.pending
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())


def test_late_approval_is_rejected_while_followup_is_streaming(client, monkeypatch):
    monkeypatch.setattr(chat_ws, 'CLIENT_TOOL_TIMEOUT_SECS', 0.05)
    resume = threading.Event()
    async def fake(turn, io):
        await io.call_client('c1', 'calendar_list_events', '{}')
        yield TextDelta('m1', 0, 'Continuing after timeout')
        await asyncio.to_thread(resume.wait, 2)
        yield TurnEnd('completed')
    _install(monkeypatch, fake)
    with client.websocket_connect('/chat/ws') as ws:
        _start(ws)
        assert ws.receive_json()['type'] == 'tool_call'
        assert ws.receive_json() == {'type': 'tool_cancelled', 'id': 'c1'}
        assert ws.receive_json()['type'] == 'delta'
        ws.send_json({'type': 'tool_approval', 'id': 'c1'})
        assert ws.receive_json() == {'type': 'tool_cancelled', 'id': 'c1'}
        resume.set()
        assert ws.receive_json()['type'] == 'done'


def test_unknown_tool_result_is_ignored(client, monkeypatch):
    _tool_turn(monkeypatch)
    with client.websocket_connect('/chat/ws') as ws:
        _start(ws)
        ws.receive_json()
        ws.send_json({'type': 'tool_result', 'id': 'other', 'ok': True, 'content': 'wrong'})
        ws.send_json({'type': 'tool_result', 'id': 'c1', 'ok': True, 'content': 'No events'})
        assert _done(ws)['text'] == 'No events'


def test_disconnect_mid_turn_cancels_and_stores_no_reply(client, monkeypatch):
    cancelled = threading.Event()
    async def blocks(turn, io):
        yield TextDelta('m1', 0, 'Working')
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.set()
            raise
    _install(monkeypatch, blocks)
    with client.websocket_connect('/chat/ws') as ws:
        sid = ws.receive_json()['session_id']
        ws.send_json({'type': 'message', 'text': 'Hi'})
        assert ws.receive_json()['type'] == 'delta'
    assert cancelled.wait(2)
    assert _roles(client, sid) == ['user']
    with gateway.store.conversation(sid):
        pass  # the lease was released


def test_disconnect_interrupts_the_session(client, monkeypatch):
    async def never(turn, io):
        yield TextDelta('m1', 0, 'Working')
        await asyncio.sleep(10)
    provider = _install(monkeypatch, never)
    with client.websocket_connect('/chat/ws') as ws:
        sid = ws.receive_json()['session_id']
        ws.send_json({'type': 'message', 'text': 'Hi'})
        assert ws.receive_json()['type'] == 'delta'
    deadline = time.monotonic() + 2
    while provider.interrupted == 0 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert provider.interrupted == 1
    assert _roles(client, sid) == ['user']


@pytest.fixture
def requests_db(client, monkeypatch):
    from bt import approvals
    db = chat_ws.store
    monkeypatch.setattr(approvals.APPROVALS, '_store', db)
    return db


def _queue(client, kind='noop'):
    from bt.approvals import APPROVALS
    return client.portal.call(APPROVALS.queue, 'mcp', kind, f'{kind} {{}}', {})


def _next(ws, kind):
    while True:
        frame = ws.receive_json()
        if frame['type'] == kind:
            return frame


def test_session_frame_lists_pending_requests(client, requests_db):
    row = _queue(client)
    with client.websocket_connect('/chat/ws') as ws:
        session = ws.receive_json()
    assert [r['id'] for r in session['requests']] == [row.id]
    assert 'arguments' not in session['requests'][0]


def test_request_frames_reach_every_socket(client, requests_db):
    with client.websocket_connect('/chat/ws') as a, client.websocket_connect('/chat/ws') as b:
        a.receive_json()
        b.receive_json()
        row = _queue(client)
        assert _next(a, 'request')['request']['id'] == row.id
        assert _next(b, 'request')['request']['summary'] == 'noop {}'
        a.send_json({'type': 'decision', 'request_id': row.id, 'decision': 'decline'})
        for ws in (a, b):
            assert _next(ws, 'request_resolved') == {
                'type': 'request_resolved', 'id': row.id, 'status': 'resolved', 'decision': 'decline'}


def _asking_turn(answers):
    from bt.approvals import APPROVALS

    async def turn(turn, io):
        answer = await APPROVALS.ask(answers['sid'], 'claude', 'Bash', 'Bash {}')
        answers['answer'] = answer
        yield TextDelta('m1', 0, f'{answer.decision}:{answer.feedback}')
        yield TurnEnd('completed')
    return turn


def test_decision_from_a_second_socket_releases_the_tool(client, monkeypatch, requests_db):
    answers = {}
    _install(monkeypatch, _asking_turn(answers))
    with client.websocket_connect('/chat/ws') as a, client.websocket_connect('/chat/ws') as b:
        answers['sid'] = a.receive_json()['session_id']
        b.receive_json()
        a.send_json({'type': 'message', 'text': 'run ls'})
        request = _next(b, 'request')['request']
        assert request['conversation_id'] == answers['sid']
        b.send_json({'type': 'decision', 'request_id': request['id'], 'decision': 'accept'})
        assert _next(a, 'done')['text'] == 'accept:None'


def test_closing_the_asking_socket_cancels_its_request(client, monkeypatch, requests_db):
    answers = {}
    _install(monkeypatch, _asking_turn(answers))
    with client.websocket_connect('/chat/ws') as b:
        b.receive_json()
        with client.websocket_connect('/chat/ws') as a:
            answers['sid'] = a.receive_json()['session_id']
            a.send_json({'type': 'message', 'text': 'run ls'})
            request = _next(b, 'request')['request']
        resolved = _next(b, 'request_resolved')
    assert resolved['id'] == request['id'] and resolved['status'] == 'cancelled'
    assert requests_db.get_request(request['id']).status == 'cancelled'


def test_message_during_a_pending_request_declines_it(client, monkeypatch, requests_db):
    answers = {}
    _install(monkeypatch, _asking_turn(answers))
    with client.websocket_connect('/chat/ws') as ws:
        answers['sid'] = ws.receive_json()['session_id']
        ws.send_json({'type': 'message', 'text': 'run ls'})
        _next(ws, 'request')
        ws.send_json({'type': 'message', 'text': 'no, use dir instead'})
        assert _next(ws, 'done')['text'] == 'decline:no, use dir instead'
    assert _roles(client, answers['sid']) == ['user', 'bt']


def test_decision_for_an_unknown_id_is_an_error(client, requests_db):
    with client.websocket_connect('/chat/ws') as ws:
        ws.receive_json()
        ws.send_json({'type': 'decision', 'request_id': 'nope', 'decision': 'accept'})
        assert ws.receive_json() == {'type': 'error', 'message': 'That request was already answered.'}
        ws.send_json({'type': 'decision', 'request_id': 'nope', 'decision': 'maybe'})
        assert ws.receive_json()['type'] == 'error'


def test_client_tool_cannot_shadow_the_reader(client, monkeypatch):
    _install(monkeypatch, _reply('Hi.'))
    tool = {'name': 'bt_conversation_read', 'description': '', 'parameters': {'type': 'object', 'properties': {}}}
    with client.websocket_connect('/chat/ws') as ws:
        ws.receive_json()
        ws.send_json({'type': 'hello', 'tools': [tool]})
        assert ws.receive_json()['message'] == 'Tools were rejected: bt_conversation_read is already a server tool.'


# ---- phase 5: the provider switch on the wire ----

from bt.llm.provider import BothUnavailable, TurnFailed


def _codex():
    return SESSIONS._providers['codex']


def test_session_frame_carries_the_conversation_provider_and_both_statuses(client):
    with client.websocket_connect('/chat/ws') as ws:
        session = ws.receive_json()
    assert session['provider'] == 'claude' and session['fallback_from'] is None
    assert [p['key'] for p in session['providers']] == ['claude', 'codex']


def test_message_provider_switches_and_done_reports_it(client, monkeypatch):
    _install(monkeypatch, codex=[_reply('C')])
    with client.websocket_connect('/chat/ws') as ws:
        sid = ws.receive_json()['session_id']
        ws.send_json({'type': 'message', 'text': 'Hi', 'provider': 'codex'})
        done = _next(ws, 'done')
    assert (done['compute'], done['provider'], done['fallback_from']) == ('codex', 'codex', None)
    assert chat_ws.store.conversation_provider(sid) == ('codex', None)


def test_fallback_frame_arrives_before_the_other_providers_text(client, monkeypatch):
    reset = time.time() + 3600
    _install(monkeypatch, [TurnEnd('failed', Failure('usage_limit', 'limit', True, reset))], codex=[_reply('C')])
    with client.websocket_connect('/chat/ws') as ws:
        ws.receive_json()
        ws.send_json({'type': 'message', 'text': 'Hi'})
        frames = [ws.receive_json() for _ in range(3)]
    assert frames[0] == {'type': 'fallback', 'from': 'claude', 'to': 'codex', 'kind': 'usage_limit', 'reset_at': reset}
    assert frames[1] == {'type': 'delta', 'text': 'C'}
    done = frames[2]
    assert (done['type'], done['compute'], done['provider'], done['fallback_from']) == ('done', 'codex', 'codex', 'claude')


def test_both_unavailable_error_lists_each_provider(client, monkeypatch):
    reset = time.time() + 3600
    _install(monkeypatch, [TurnEnd('failed', Failure('usage_limit', 'limit', True, reset))],
             codex=[[TurnEnd('failed', Failure('auth', 'auth', False))]])
    with client.websocket_connect('/chat/ws') as ws:
        ws.receive_json()
        ws.send_json({'type': 'message', 'text': 'Hi'})
        error = _next(ws, 'error')
    assert error['message'] == 'Claude and Codex are both unavailable.'
    assert error['failures'] == [
        {'provider': 'claude', 'kind': 'usage_limit', 'message': "Claude's usage limit was reached.", 'reset_at': reset},
        {'provider': 'codex', 'kind': 'auth', 'message': 'Codex is signed out. Sign in from BT\'s settings in the Mac app.'},
    ]


def test_message_during_turn_does_not_switch(client, monkeypatch):
    async def forever(turn, io):
        yield TextDelta('m1', 0, 'thinking')
        await asyncio.Event().wait()
        yield TurnEnd('completed')
    _install(monkeypatch, forever, codex=[_reply('C')])
    with client.websocket_connect('/chat/ws') as ws:
        sid = ws.receive_json()['session_id']
        ws.send_json({'type': 'message', 'text': 'Hi', 'provider': 'claude'})
        _next(ws, 'delta')
        ws.send_json({'type': 'message', 'text': 'switch', 'provider': 'codex'})
        assert _next(ws, 'error')['message'] == 'Wait for the current reply.'
    assert chat_ws.store.conversation_provider(sid) == ('claude', None)
    assert _codex().turns == []


def test_message_during_approval_does_not_switch(client, monkeypatch, requests_db):
    answers = {}
    _install(monkeypatch, _asking_turn(answers), codex=[_reply('C')])
    with client.websocket_connect('/chat/ws') as ws:
        answers['sid'] = ws.receive_json()['session_id']
        ws.send_json({'type': 'message', 'text': 'run ls', 'provider': 'claude'})
        _next(ws, 'request')
        ws.send_json({'type': 'message', 'text': 'no', 'provider': 'codex'})
        assert _next(ws, 'done')['text'] == 'decline:no'
    assert requests_db.conversation_provider(answers['sid']) == ('claude', None)
    assert _codex().turns == []


def test_status_change_is_pushed_to_open_sockets(client):
    with client.websocket_connect('/chat/ws') as a, client.websocket_connect('/chat/ws') as b:
        a.receive_json()
        b.receive_json()
        client.portal.call(STATUS.mark_limited, 'codex', time.time() + 3600)
        for ws in (a, b):
            [codex] = _next(ws, 'providers')['providers']
            assert (codex['key'], codex['status']) == ('codex', 'limited')


def test_session_frame_is_not_older_than_a_reset_during_connect(client, monkeypatch):
    pending = chat_ws.APPROVALS.pending

    def slow_pending():
        time.sleep(0.6)  # the limit resets meanwhile
        return pending()

    monkeypatch.setattr(chat_ws.APPROVALS, 'pending', slow_pending)
    client.portal.call(STATUS.mark_limited, 'claude', time.time() + 0.3)
    with client.websocket_connect('/chat/ws') as ws:
        frame = ws.receive_json()
        assert frame['type'] == 'session'
        assert frame['providers'][0]['status'] == 'ready'


def test_codex_limit_message_names_codex():
    failure = Failure('usage_limit', 'limit', True, None)
    assert chat_ws.failure_reply(TurnFailed(failure, True, 'codex')) == ("Codex's usage limit was reached.", {})


def test_an_oversized_frame_closes_the_socket(client):
    with client.websocket_connect('/chat/ws') as ws:
        ws.receive_json()
        ws.send_json({'type': 'tool_result', 'id': 'x', 'ok': True, 'content': 'x' * 64_000})
        ws.send_json({'type': 'nonsense'})  # answered with an error if the socket is still open
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
    assert closed.value.code == 1009
