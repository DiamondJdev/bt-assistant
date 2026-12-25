import asyncio
import json
import logging
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

from bt import config
from bt.companion import direct, tools
from bt.llm.codex import CodexProvider
from bt.llm.codex_rpc import AppServer
from bt.tools.registry import ToolFailure
from fakes.codex_replay import read_log, sent, use_fixture
from test_companion_direct import Claude, asked, claude_lines, codex_lines, root, sync  # noqa: F401

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/companion/v1.json').read_text())
TOOLS = FIXTURE['live']['start']['body']['tools']
READ = 'calendar_list_events'
DECLARED = tuple({'type': 'function', 'function': t} for t in TOOLS)
ARGS = {'start': '2026-12-22'}
CALL = {'replay': 'call_tool', 'name': READ, 'arguments': ARGS}


class App:
    """The Mac's side of the pipe: records frames and answers each tool request, unless told not to."""

    def __init__(self, reply=None):
        self.frames, self.reply = [], {'ok': True, 'content': 'Events: none.'} if reply is None else reply

    async def send(self, kind, id, **body):
        self.frames.append((kind, id, body))
        if kind == 'tool_request' and self.reply:
            asyncio.get_running_loop().call_soon(tools.answer, id, self.reply)

    @property
    def requests(self):
        return [body for kind, _, body in self.frames if kind == 'tool_request']


class Codex(CodexProvider):
    """The real adapter. Its status comes from the one shared app-server, which can't cross event loops."""

    def __init__(self):
        super().__init__(AppServer())

    async def status(self):
        return SimpleNamespace(status='ready')


def with_call(rows, call=CALL):
    # After Claude's init line, or after Codex's turn/start reply.
    at = 1 if rows[0].get('type') == 'system' else 4
    return [*rows[:at], call, *rows[at:]]


def test_the_app_s_start_frame_is_read():
    start = direct._parse(FIXTURE['live']['start']['body'] | {'context': 'Tuesday'})
    assert (start.provider, start.text, start.context) == ('claude', 'Hello', 'Tuesday')


@pytest.fixture
def run(monkeypatch, tmp_path):
    """Run one turn on a fake CLI that calls a tool. Returns the end, what the model read, and the CLI's view."""
    async def run(selected, app, call=CALL, offered=TOOLS, **ends):
        if selected == 'claude':
            provider = Claude(tmp_path, with_call(claude_lines(**ends or {'text': 'ok'}), call))
        else:
            log = use_fixture(monkeypatch, tmp_path, with_call(codex_lines(**ends or {'text': 'ok'}), call))
            provider = Codex()
        monkeypatch.setattr(direct, 'provider_for', lambda key: provider)
        body = {'provider': selected} | ({} if offered is None else {'tools': offered})
        ended = await direct.start_turn(asked(**body), app.send)
        if selected == 'claude':
            return ended, provider.transports[0].tool_results, provider
        await provider.server.close()
        replies = [m['tool_result'] for m in read_log(log) if 'tool_result' in m]
        return ended, [r and r['content'][0]['text'] for r in replies], log
    return run


@pytest.mark.parametrize('selected', ['claude', 'codex'])
@sync
async def test_an_offered_read_runs_once_through_the_app(run, caplog, selected):
    caplog.set_level(logging.DEBUG)
    app = App()
    ended, read, _ = await run(selected, app)
    assert ended['status'] == 'completed' and ended['text'] == 'ok'
    assert app.requests == [{'turn': 't1', 'name': READ, 'arguments': ARGS}]
    assert read == ['Events: none.']
    assert tools._waiting == {}
    assert not Path(config.get_config().db_path).exists() and not Path(config.get_config().memory_dir).exists()
    assert '2026-12-22' not in caplog.text and 'Events: none' not in caplog.text


@pytest.mark.parametrize('selected', ['claude', 'codex'])
@sync
async def test_the_model_reads_a_refusal_from_the_app(run, selected):
    app = App({'ok': False, 'content': 'BT may not use that.'})
    _, read, _ = await run(selected, app)
    assert read == [f'{READ} failed: BT may not use that.']


@pytest.mark.parametrize('reply', [{'ok': False, 'content': 'No.'}, {'ok': True, 'content': 3}, None])
@sync
async def test_every_failed_call_is_a_failure_to_the_provider(monkeypatch, reply):
    monkeypatch.setattr(tools, 'CALL_SECONDS', 0.01)
    app = App(reply)
    if reply is None:
        app.reply = None  # never answers
    turn = tools.TurnTools('t1', (), app.send)
    assert isinstance(await turn.call('c1', READ, '{}'), ToolFailure)
    turn.close()
    assert isinstance(await turn.call('c2', READ, '{}'), ToolFailure)


# The replay calls the tool server without asking can_use_tool, as a CLI that skipped the prompt would.
@pytest.mark.parametrize('selected', ['claude', 'codex'])
@pytest.mark.parametrize('name', ['calendar_delete_event', 'memory_write', 'bt_conversation_read'])
@sync
async def test_a_tool_that_was_not_offered_never_reaches_the_app(run, selected, name):
    app = App()
    _, read, _ = await run(selected, app, {**CALL, 'name': name})
    assert app.requests == [] and name in read[0]


def test_only_offered_tools_are_listed():
    from bt.llm.provider import Conversation, TurnIO
    from bt.llm.tool_catalog import client_catalog
    declared = tuple({'type': 'function', 'function': t} for t in TOOLS)
    assert [t.name for t in client_catalog(Conversation('s', None, declared), TurnIO)] == [READ]
    assert client_catalog(Conversation('s', None), TurnIO) == []


@sync
async def test_codex_gets_a_loopback_server_only_when_tools_are_offered(monkeypatch, tmp_path, run):
    _, _, log = await run('codex', App())
    server = sent(log, 'thread/start')[0]['params']['config']['mcp_servers']['bt']
    assert server['url'].startswith('http://127.0.0.1:') and server['url'] != config.get_config().mcp_url
    bare = use_fixture(monkeypatch, tmp_path, codex_lines(text='x'))
    provider = Codex()
    monkeypatch.setattr(direct, 'provider_for', lambda key: provider)
    await direct.start_turn(asked(provider='codex', tools=[]), App().send)
    assert 'mcp_servers' not in sent(bare, 'thread/start')[0]['params']['config']
    await provider.server.close()


def post(url, headers, host=None):
    body = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': READ, 'arguments': ARGS}}).encode()
    headers = {'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream', **headers} | ({'Host': host} if host else {})
    try:
        with urllib.request.urlopen(urllib.request.Request(url, body, headers), timeout=5) as reply:
            return reply.status
    except urllib.error.HTTPError as error:
        return error.code
    except urllib.error.URLError:
        return 'refused'


@sync
async def test_the_listener_needs_its_own_token_and_host():
    app = App()
    async with tools.turn_tools('t1', DECLARED, app.send, listen=True) as granted:
        url, token = granted.server
        good = {'Authorization': f'Bearer {token}'}
        assert await asyncio.to_thread(post, url, {}) == 401
        assert await asyncio.to_thread(post, url, {'Authorization': f'Bearer {token}x'}) == 401
        assert await asyncio.to_thread(post, url, good, 'evil.example') == 421
        assert app.requests == []
        assert await asyncio.to_thread(post, url, good) == 200
        async with tools.turn_tools('t2', DECLARED, app.send, listen=True) as other:
            assert await asyncio.to_thread(post, other.server[0], good) == 401
    assert len(app.requests) == 1


@sync
async def test_token_expires_with_turn():
    app = App()
    async with tools.turn_tools('t1', DECLARED, app.send, listen=True) as granted:
        url, token = granted.server
        granted.close()
        assert await asyncio.to_thread(post, url, {'Authorization': f'Bearer {token}'}) == 401
        # Claude's tools run in this process, so there is no token to expire.
        assert 'not available' in await granted.call('c', READ, '{}')
    assert await asyncio.to_thread(post, url, {'Authorization': f'Bearer {token}'}) == 'refused'
    assert app.requests == []


@pytest.mark.parametrize('ends', [{'text': 'ok'}, {'text': 'half', 'error': 'other'}, {'text': 'half', 'crash': True}])
@sync
async def test_every_kind_of_end_closes_the_tools(monkeypatch, run, ends):
    kept = []
    original = tools.TurnTools.__init__

    def spy(self, *args):
        original(self, *args)
        kept.append(self)
    monkeypatch.setattr(tools.TurnTools, '__init__', spy)
    app = App()
    await run('codex', app, **ends)
    url, token = kept[0].server
    assert await asyncio.to_thread(post, url, {'Authorization': f'Bearer {token}'}) == 'refused'
    assert 'not available' in await kept[0].call('c', READ, '{}')
    assert len(app.requests) == 1


@sync
async def test_cancelling_a_turn_ends_its_waiting_call(monkeypatch, tmp_path):
    rows = claude_lines(text='x')
    provider = Claude(tmp_path, [rows[0], CALL, *rows[1:]])
    monkeypatch.setattr(direct, 'provider_for', lambda key: provider)
    monkeypatch.setattr(direct, 'DRAIN_SECONDS', 0.2)
    app = App(reply=False)
    task = asyncio.create_task(direct.start_turn(asked(tools=TOOLS), app.send))
    while not app.requests:
        await asyncio.sleep(0.01)
    task.cancel()
    assert (await asyncio.wait_for(task, 3))['status'] == 'interrupted'
    assert tools._waiting == {}


@sync
async def test_a_silent_app_does_not_hold_the_turn(monkeypatch, run):
    monkeypatch.setattr(tools, 'CALL_SECONDS', 0.05)
    ended, read, _ = await run('claude', App(reply=False))
    assert ended['status'] == 'completed' and 'in time' in read[0]


@sync
async def test_late_and_repeated_answers_are_ignored():
    app = App(reply=False)
    async with tools.turn_tools('t1', DECLARED, app.send, listen=False) as granted:
        call = asyncio.create_task(granted.call('c1', READ, '{}'))
        await asyncio.sleep(0)
        tools.answer('c1', {'ok': True, 'content': 'first'})
        tools.answer('c1', {'ok': True, 'content': 'second'})
        assert await call == 'first'
    tools.answer('c1', {'ok': True, 'content': 'late'})
    assert tools._waiting == {}


@pytest.mark.parametrize('body', [{}, {'ok': 1, 'content': 'x'}, {'ok': True, 'content': 7}])
@sync
async def test_an_unreadable_answer_is_a_failure(body):
    async with tools.turn_tools('t1', DECLARED, App(body or {'content': None}).send, listen=False) as granted:
        assert (await granted.call('c1', READ, '{}')).startswith(f'{READ} failed')


@pytest.mark.parametrize('offered', [
    'x', [7], [{'name': ''}], [{'name': 'a b', 'description': '', 'parameters': {}}],
    [{'name': 'a', 'description': '', 'parameters': []}], [{'name': 'a', 'description': 3, 'parameters': {}}], [TOOLS[0], TOOLS[0]],
])
@sync
async def test_unreadable_tools_refuse_the_turn(offered):
    ended = await direct.start_turn(asked(tools=offered), App().send)
    assert ended == {'status': 'failed', 'code': 'invalid'}


def test_the_listener_leaves_the_companions_signals_alone():
    import signal

    async def go():
        before = [signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)]
        async with tools.turn_tools('t1', DECLARED, App().send, listen=True) as granted:
            await asyncio.to_thread(post, granted.server[0], {})
            assert [signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGINT)] == before
    asyncio.run(go())


@sync
async def test_an_interrupt_while_the_listener_closes_keeps_the_reply(monkeypatch, tmp_path):
    use_fixture(monkeypatch, tmp_path, with_call(codex_lines(text='ok')))
    provider = Codex()
    monkeypatch.setattr(direct, 'provider_for', lambda key: provider)
    closing = asyncio.Event()
    shutdown = tools._Server.shutdown

    async def slow(self, sockets=None):
        closing.set()
        await shutdown(self, sockets)

    monkeypatch.setattr(tools._Server, 'shutdown', slow)
    work = asyncio.create_task(direct.start_turn(asked(provider='codex', tools=TOOLS), App().send))
    await asyncio.wait_for(closing.wait(), 10)
    work.cancel()
    try:
        ended = await work
    finally:
        await provider.server.close()
    assert ended['status'] == 'completed' and ended['text'] == 'ok' and ended['native_ref']


@pytest.mark.parametrize('request_line, sent', [('GET', b''), ('POST', b'{"jsonrpc"')])
@sync
async def test_an_open_request_does_not_hold_the_turn(request_line, sent):
    async def close_with_one_open():
        async with tools.turn_tools('t1', DECLARED, App().send, listen=True) as turn:
            url, token = turn.server
            host = url.split('/')[2]
            reader, writer = await asyncio.open_connection(*host.split(':'))
            writer.write((
                f'{request_line} /mcp HTTP/1.1\r\nHost: {host}\r\nAuthorization: Bearer {token}\r\n'
                'Accept: application/json, text/event-stream\r\nContent-Type: application/json\r\n'
                f'Content-Length: {len(sent) and 500}\r\n\r\n').encode() + sent)
            await writer.drain()
            await asyncio.sleep(0.3)
        writer.close()
    await asyncio.wait_for(close_with_one_open(), 3)
