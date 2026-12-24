import sys
import time
import asyncio
import sys
import time
import functools
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from bt import config
from bt.companion import direct
from bt.companion.profiles import login_path, profile_env
from bt.llm import capabilities
from bt.llm.claude import ClaudeProvider
from bt.llm.capabilities import Controls, Model, Observed
from bt.llm.codex import CodexProvider
from bt.llm.codex_rpc import AppServer, default_argv
from bt.llm.provider import Conversation, TextDelta, TurnEnd, TurnInput, TurnIO
from bt.llm.status import STATUS
from bt.personality import system_prompt
from fakes.claude_replay import ReplayTransport
from fakes.codex_replay import FIXTURES as CODEX, read_log, sent, until, use_fixture

FAKES = Path(__file__).parent / 'fakes'
SESSION = '00000000-0000-4000-8000-000000000001'
THREAD = '00000000-0000-7000-8000-000000000001'
TURN = '00000000-0000-7000-8000-000000000002'
CLAUDE_MODELS = [
    {'value': 'default', 'displayName': 'Default', 'supportedEffortLevels': ['low', 'high']},
    {'value': 'opus', 'displayName': 'Opus', 'supportedEffortLevels': ['low', 'high']},
    {'value': 'plain', 'displayName': 'Plain'},
]


def sync(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return asyncio.run(asyncio.wait_for(fn(*args, **kwargs), 15))
    return wrapper


@pytest.fixture(autouse=True)
def root(monkeypatch, tmp_path):
    """A companion process's environment, with the fake CLIs first on PATH."""
    root = tmp_path / 'profile'
    root.mkdir()
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    monkeypatch.setenv('PATH', f'{FAKES}:/usr/bin:/bin')
    for name in ('SHELL', 'BT_CLAUDE_BIN', 'BT_CODEX_BIN', 'BT_DB_PATH', 'BT_MEMORY_DIR'):
        monkeypatch.delenv(name, raising=False)
    for name, value in (profile_env(root, 'claude') | profile_env(root, 'codex')).items():
        monkeypatch.setenv(name, value)

    def reset():
        config._config = None
        STATUS._cache.clear()
        STATUS._limited.clear()
        STATUS.rejected.clear()
        capabilities._LISTED.clear()

    reset()
    yield root
    reset()


# -- fakes --

def claude_lines(*, text=None, error=None, session=SESSION):
    rows = [{'type': 'system', 'subtype': 'init', 'session_id': session, 'uuid': 'u'}]
    if text:
        rows += [{'type': 'stream_event', 'uuid': 'u', 'session_id': session, 'parent_tool_use_id': None, 'event': e} for e in (
            {'type': 'message_start', 'message': {'id': 'm'}},
            {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': text}},
        )]
    return rows + [{
        'type': 'result', 'subtype': 'success', 'duration_ms': 1, 'duration_api_ms': 1, 'num_turns': 1,
        'session_id': session, 'usage': {}, 'is_error': error is not None, 'api_error_status': error,
    }]


def codex_lines(*, text=None, error=None, crash=False, start='thread/start'):
    ids = {'threadId': THREAD, 'turnId': TURN}
    rows = [
        {'replay': 'expect', 'method': start}, {'id': '@', 'result': {'thread': {'id': THREAD}, 'model': 'm'}},
        {'replay': 'expect', 'method': 'turn/start'}, {'id': '@', 'result': {'turn': {'id': TURN, 'status': 'inProgress'}}},
    ]
    if text:
        rows.append({'method': 'item/agentMessage/delta', 'params': {**ids, 'itemId': 'i', 'delta': text}})
    if crash:
        return rows + [{'replay': 'exit', 'code': 3}]
    turn = {'id': TURN, 'status': 'failed' if error else 'completed', 'error': error and {'message': 'x', 'codexErrorInfo': error}}
    return rows + [
        {'method': 'turn/completed', 'params': {'threadId': THREAD, 'turn': turn}},
        {'replay': 'expect', 'method': 'thread/unsubscribe'}, {'id': '@', 'result': {}},
        {'method': 'thread/closed', 'params': {'threadId': THREAD}},
    ]


class Claude(ClaudeProvider):
    """The real adapter over a replayed CLI, recording what it was asked for."""

    def __init__(self, tmp_path, rows, die=None):
        path = tmp_path / 'claude.ndjson'
        path.write_text(''.join(json.dumps(r) + '\n' for r in rows))
        self.transports, self.opened = [], []

        def transport():
            self.transports.append(ReplayTransport(path, die))
            return self.transports[-1]

        super().__init__(transport)

    async def open_session(self, conv, resume_ref):
        self.opened.append((conv, resume_ref))
        return await super().open_session(conv, resume_ref)

    async def models(self):
        return [direct_model(m) for m in CLAUDE_MODELS]


def direct_model(m):
    from bt.llm.claude import model_info
    return model_info(m)


async def collect(provider, conv, ref=None, text='hi'):
    return [e async for e in direct.stream_direct(provider, conv, TurnInput(text, 'NOTE', []), TurnIO(), ref)]


# -- one provider, one end --

CASES = {
    'quota': (dict(error=429), dict(error='usageLimitExceeded'), 'usage_limit', ''),
    'auth': (dict(error=401), dict(error='unauthorized'), 'auth', ''),
    'crash': (dict(die=1), dict(crash=True), 'crashed', ''),
    'partial output': (dict(text='half', error=500), dict(text='half', error='other'), 'other', 'half'),
}


@pytest.mark.parametrize('selected', ['claude', 'codex'])
@pytest.mark.parametrize('case', CASES)
@sync
async def test_direct_never_switches(monkeypatch, tmp_path, selected, case):
    claude_args, codex_args, kind, text = CASES[case]
    attempted = []
    for cls in (ClaudeProvider, CodexProvider):
        original = cls.open_session

        async def spy(self, conv, ref, original=original):
            attempted.append(self.key)
            return await original(self, conv, ref)
        monkeypatch.setattr(cls, 'open_session', spy)
    log = use_fixture(monkeypatch, tmp_path, codex_lines(**codex_args))
    server = AppServer()
    if selected == 'claude':
        args = dict(claude_args)
        die = args.pop('die', None)
        provider = Claude(tmp_path, claude_lines(**args), die)
        conv = Conversation('s1', None, model='opus', effort='high')
    else:
        provider = CodexProvider(server)
        conv = Conversation('s1', None, model='gpt-x', effort='high')

    events = await collect(provider, conv)

    ends = [e for e in events if isinstance(e, TurnEnd)]
    assert attempted == [selected]
    assert len(ends) == 1 and events[-1] is ends[0]
    assert ends[0].status == 'failed' and ends[0].failure.kind == kind
    assert ''.join(e.chunk for e in events if isinstance(e, TextDelta)) == text
    if kind == 'usage_limit':
        assert ends[0].failure.reset_at is None  # the provider didn't say, so nobody guesses
    if selected == 'codex':
        assert sent(log, 'thread/start')[0]['params']['model'] == 'gpt-x'
        assert sent(log, 'turn/start')[0]['params']['effort'] == 'high'
        await server.close()


@sync
async def test_a_provider_that_cannot_open_is_one_failed_end(monkeypatch):
    class Broken:
        key = model = 'codex'

        async def open_session(self, conv, ref):
            raise OSError('private words')

    events = await collect(Broken(), Conversation('s1', None))
    assert [e.status for e in events] == ['failed']
    assert events[0].failure.kind == 'crashed' and 'private' not in events[0].failure.message


@sync
async def test_second_turn_uses_only_its_own_reference(monkeypatch, tmp_path):
    claude = Claude(tmp_path, claude_lines(text='one'))
    first = (await collect(claude, Conversation('s1', None)))[-1]
    assert first == TurnEnd('completed', native_ref=SESSION)
    second = (await collect(claude, Conversation('s1', None), first.native_ref))[-1]
    assert second.status == 'completed'
    assert [ref for _, ref in claude.opened] == [None, SESSION]

    log = use_fixture(monkeypatch, tmp_path, codex_lines(text='two', start='thread/resume'))
    server = AppServer()
    end = (await collect(CodexProvider(server), Conversation('s1', None), THREAD))[-1]
    assert end == TurnEnd('completed', native_ref=THREAD)
    assert sent(log, 'thread/start') == [] and sent(log, 'thread/resume')[0]['params']['threadId'] == THREAD
    await server.close()


@sync
async def test_cancelling_interrupts_drains_and_still_ends_once(tmp_path):
    rows = claude_lines(text='half')
    provider = Claude(tmp_path, [*rows[:-1], {'replay': 'wait_interrupt'}, {**rows[-1], 'is_error': True}])
    events = []

    async def consume():
        async for event in direct.stream_direct(provider, Conversation('s1', None), TurnInput('hi', '', []), TurnIO(), None):
            events.append(event)

    task = asyncio.create_task(consume())
    await until(lambda: events)
    task.cancel()
    await asyncio.wait_for(task, 3)
    assert events[-1] == TurnEnd('interrupted', native_ref=SESSION)
    assert sum(isinstance(e, TurnEnd) for e in events) == 1


# -- the profile --

def test_profile_env_is_scoped(monkeypatch, tmp_path):
    monkeypatch.setenv('USER', 'someone')
    monkeypatch.setenv('ANTHROPIC_BASE_URL', 'https://elsewhere.invalid')
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', '/elsewhere')
    monkeypatch.setenv('CODEX_API_KEY', 'not-a-real-key')
    root = tmp_path / 'other'
    for provider in ('claude', 'codex'):
        env = profile_env(root, provider)
        assert env['HOME'] == str(tmp_path / 'home') and env['USER'] == 'someone'
        assert not {'ANTHROPIC_BASE_URL', 'CLAUDE_CONFIG_DIR', 'CODEX_API_KEY'} & env.keys()
        assert env['BT_DIRECT'] == '1' and env['BT_TOOLS'] == '0'
    assert profile_env(root, 'codex')['CODEX_HOME'] == str(root / 'codex-home')
    assert 'CODEX_HOME' not in profile_env(root, 'claude')
    assert profile_env(root, 'claude')['BT_CLAUDE_BIN'] == str(FAKES / 'claude')
    assert profile_env(root, 'codex')['BT_CODEX_BIN'] == str(FAKES / 'codex')
    with pytest.raises(ValueError):
        profile_env(root, 'ollama')


@pytest.mark.parametrize('name', ['ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'OPENAI_API_KEY'])
def test_profile_env_refuses_api_keys(monkeypatch, tmp_path, name):
    monkeypatch.setenv(name, 'not-a-real-key')
    with pytest.raises(ValueError, match=name) as error:
        profile_env(tmp_path, 'claude')
    assert 'not-a-real-key' not in str(error.value)


def test_login_path_comes_from_the_shell(tmp_path):
    def shell(body):
        path = tmp_path / 'shell'
        path.write_text(f'#!/bin/sh\n{body}\n')
        path.chmod(0o755)
        return str(path)

    login_path.cache_clear()
    noisy = login_path(shell('echo welcome; export PATH=/from/login:/usr/bin; eval "$2"'))
    assert noisy.split(':')[0] == '/from/login' and '/opt/homebrew/bin' in noisy.split(':')
    login_path.cache_clear()
    broken = login_path(shell('exit 3'))
    assert '/usr/bin' in broken.split(':') and '/opt/homebrew/bin' in broken.split(':')
    login_path.cache_clear()


def test_a_background_program_cannot_hold_up_the_login_path(tmp_path):
    shell = tmp_path / 'shell'
    daemon = f"{sys.executable} -c 'import os, time; os.setsid(); time.sleep(4)' &"
    shell.write_text(f'#!/bin/sh\n{daemon}\nexport PATH=/from/login\neval "$2"\n')
    shell.chmod(0o755)
    login_path.cache_clear()
    began = time.monotonic()
    assert login_path(str(shell)).startswith('/from/login:')
    assert time.monotonic() - began < 3
    login_path.cache_clear()


def test_a_shell_that_hangs_is_stopped(monkeypatch, tmp_path):
    monkeypatch.setattr('bt.companion.profiles.SHELL_SECONDS', 0.3)
    shell = tmp_path / 'shell'
    shell.write_text('#!/bin/sh\nsleep 30\n')
    shell.chmod(0o755)
    login_path.cache_clear()
    assert '/usr/bin' in login_path(str(shell)).split(':')
    login_path.cache_clear()


def test_everything_the_companion_keeps_is_under_its_root(root):
    cfg = config.get_config()
    for path in (cfg.codex_home, cfg.codex_cwd, cfg.claude_cwd, cfg.db_path, cfg.memory_dir):
        assert Path(path).is_relative_to(root)


# -- no tools or approvals until the Mac grants them --

@sync
async def test_codex_gets_no_shell_apps_or_bt_server(monkeypatch, tmp_path):
    log = use_fixture(monkeypatch, tmp_path, codex_lines(text='x'))
    server = AppServer()
    session = await CodexProvider(server).open_session(Conversation('s1', None), None)
    assert 'mcp_servers' not in sent(log, 'thread/start')[0]['params']['config']
    argv = default_argv()
    for feature in ('shell_tool', 'view_image', 'apps', 'goals', 'plugins'):
        assert f'features.{feature}=false' in argv
    assert 'agents.enabled=false' in argv
    session._in_turn = True
    for method in ('item/commandExecution/requestApproval', 'item/fileChange/requestApproval'):
        assert await session.on_request(method, {'command': 'cat ~/.ssh/id_rsa'}) == {'decision': 'decline'}
    asked = {'serverName': 'codex_apps', 'message': 'Send it?'}
    assert (await session.on_request('mcpServer/elicitation/request', asked))['action'] == 'decline'
    assert read_log(log)[0]['codex_home'] == read_log(log)[0]['home'] == config.get_config().codex_home
    await server.close()
    assert not Path(config.get_config().db_path).exists()


@sync
async def test_claude_tools_are_refused_without_a_saved_request(tmp_path):
    rows = claude_lines(text='x')
    provider = Claude(tmp_path, [rows[0], {'replay': 'can_use_tool', 'tool_name': 'Bash', 'input': {'command': 'ls'}}, *rows[1:]])
    end = (await collect(provider, Conversation('s1', None)))[-1]
    assert end.status == 'completed'
    assert provider.transports[0].permission_results[0]['behavior'] == 'deny'
    assert not Path(config.get_config().db_path).exists()


# -- the start frame --

def asked(**body):
    return {'v': 1, 'type': 'start', 'id': 't1', 'body': {
        'provider': 'claude', 'session_id': 's1', 'resume_ref': None, 'revision': 3, 'seen_revision': 0,
        'history': [{'role': 'user', 'text': 'Earlier'}, {'role': 'bt', 'text': 'Sure'}, {'role': 'user', 'text': 'Now'}], **body,
    }}


@pytest.fixture
def claude(monkeypatch, tmp_path):
    provider = Claude(tmp_path, claude_lines(text='Olá'))
    monkeypatch.setattr(direct, 'provider_for', lambda key: provider)
    return provider


async def start(**body):
    frames = []

    async def send(kind, id, **body):
        frames.append((kind, id, body))
    return await direct.start_turn(asked(**body), send), frames


@sync
async def test_start_streams_and_returns_text_and_reference(claude):
    ended, frames = await start(model='opus', effort='high')
    assert frames == [('delta', 't1', {'text': 'Olá'})]
    assert ended == {'status': 'completed', 'text': 'Olá', 'native_ref': SESSION}
    conv, ref = claude.opened[0]
    assert (conv.model, conv.effort, ref) == ('opus', 'high', None)
    message = next(w for w in claude.transports[0].writes if w.get('type') == 'user')['message']['content']
    assert 'Pilot: Earlier' in message and 'BT: Sure' in message and message.index('Sure') < message.index('Now')


# The CLI compacts before the model is full, but gives the model's size until its next turn takes that up.
@pytest.mark.parametrize('sizes', [
    {'maxTokens': 400_000, 'autoWindow': 400_000}, {'maxTokens': 1_000_000, 'autoWindowAhead': 400_000}, {'maxTokens': 400_000, 'autoWindow': None},
])
@sync
async def test_a_finished_turn_says_how_full_the_conversation_is(monkeypatch, claude, sizes):
    async def usage(self):
        return {'totalTokens': 12_830} | sizes
    monkeypatch.setattr('bt.llm.claude.ClaudeSDKClient.get_context_usage', usage)
    ended, _ = await start(model='opus')
    assert ended['context'] == {'used': 12_830, 'window': 400_000}


@sync
async def test_stopping_after_the_reply_is_complete_keeps_it(monkeypatch, claude):
    asked_it = asyncio.Event()

    async def usage(self):
        asked_it.set()
        await asyncio.sleep(60)
    monkeypatch.setattr('bt.llm.claude.ClaudeSDKClient.get_context_usage', usage)
    task = asyncio.create_task(start(model='opus'))
    await asyncio.wait_for(asked_it.wait(), 3)
    task.cancel()
    ended, _ = await asyncio.wait_for(task, 3)
    assert (ended['status'], ended['text']) == ('completed', 'Olá')


@pytest.mark.parametrize('answer', [{}, {'totalTokens': None}, RuntimeError('x')])
@sync
async def test_a_cli_that_cannot_say_how_full_it_is_still_finishes(monkeypatch, claude, answer):
    async def usage(self):
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr('bt.llm.claude.ClaudeSDKClient.get_context_usage', usage)
    ended, _ = await start(model='opus')
    assert ended['status'] == 'completed' and 'context' not in ended


@pytest.mark.parametrize('seen, expected', [(2, ['Now']), (1, ['BT: Sure', 'Now'])])
@sync
async def test_a_resumed_session_gets_only_what_it_missed(claude, seen, expected):
    await start(resume_ref=SESSION, seen_revision=seen)
    message = next(w for w in claude.transports[0].writes if w.get('type') == 'user')['message']['content']
    assert claude.opened[0][1] == SESSION
    assert 'Earlier in' not in message and 'Pilot: Earlier' not in message
    assert all(e in message for e in expected) and ('Sure' in message) == (seen == 1)


@pytest.mark.parametrize('body, code', [
    ({'effort': 'max'}, 'unsupported_effort'), ({'model': 'plain', 'effort': 'low'}, 'unsupported_effort'),
    ({'model': 'gpt-x'}, 'unsupported_model'), ({'provider': 'ollama'}, 'invalid'), ({'history': []}, 'invalid'),
    ({'history': [{'role': 'bt', 'text': 'x'}]}, 'invalid'), ({'session_id': ''}, 'invalid'), ({'seen_revision': 3}, 'invalid'), ({'effort': 3}, 'invalid'),
    ({'history': 'Now'}, 'invalid'), ({'resume_ref': 7}, 'invalid'), ({'history': [{'role': 'user', 'text': ' '}]}, 'invalid'),
])
@sync
async def test_a_bad_start_never_opens_a_session(claude, body, code):
    ended, frames = await start(**body)
    assert ended['status'] == 'failed' and ended['code'] == code
    assert claude.opened == [] and frames == []


@sync
async def test_a_signed_out_provider_says_so_before_sending(monkeypatch, claude):
    monkeypatch.setenv('FAKE_CLAUDE_AUTH', '{"loggedIn": false}')
    ended, _ = await start()
    assert ended['code'] == 'auth' and 'Terminal' in ended['message']
    assert claude.opened == []


@pytest.mark.parametrize('selected, message', [
    ('claude', 'Claude rejected the sign-in. Run `claude auth login` in Terminal.'),
    ('codex', "Codex rejected the sign-in. Sign in from BT's settings."),
])
@sync
async def test_a_sign_in_rejected_during_the_turn_says_where_to_sign_in(monkeypatch, tmp_path, selected, message):
    use_fixture(monkeypatch, tmp_path, codex_lines(error='unauthorized'))
    server = AppServer()
    monkeypatch.setattr('bt.llm.codex_rpc.APP_SERVER', server)  # the status check uses the shared one
    provider = Claude(tmp_path, claude_lines(error=401)) if selected == 'claude' else CodexProvider(server)
    monkeypatch.setattr(direct, 'provider_for', lambda key: provider)
    ended, _ = await start(provider=selected)
    await server.close()
    assert (ended['status'], ended['code'], ended['message']) == ('failed', 'auth', message)


@sync
async def test_a_dead_pipe_stops_the_provider(monkeypatch, tmp_path):
    rows = claude_lines(text='half')
    provider = Claude(tmp_path, [*rows[:-1], {'replay': 'wait_interrupt'}, rows[-1]])
    monkeypatch.setattr(direct, 'provider_for', lambda key: provider)

    async def send(kind, id, **body):
        raise ConnectionResetError
    with pytest.raises(ConnectionResetError):
        await direct.start_turn(asked(), send)
    assert any(w.get('request', {}).get('subtype') == 'interrupt' for w in provider.transports[0].writes)


@sync
async def test_cancelling_while_sending_keeps_the_partial_reply(monkeypatch, tmp_path):
    rows = claude_lines(text='half')
    provider = Claude(tmp_path, [*rows[:-1], {'replay': 'wait_interrupt'}, {**rows[-1], 'is_error': True}])
    monkeypatch.setattr(direct, 'provider_for', lambda key: provider)
    sending = asyncio.Event()

    async def send(kind, id, **body):
        sending.set()
        await asyncio.sleep(60)
    task = asyncio.create_task(direct.start_turn(asked(), send))
    await asyncio.wait_for(sending.wait(), 3)
    task.cancel()
    assert await asyncio.wait_for(task, 3) == {'status': 'interrupted', 'text': 'half', 'native_ref': SESSION}


# -- status and sign-in --

@sync
async def test_status_reports_capabilities(claude):
    body = await direct.status({'provider': 'claude'})
    assert body['provider']['signed_in'] is True and body['provider']['version'] == '2.1.330'
    found = body['capabilities']
    assert (found['host'], found['provider'], found['version'], found['usage']) == ('mac', 'claude', '2.1.330', [])
    assert [(m['id'], m['name'], m['default'], m['efforts'], m['context']) for m in found['models']] == [
        ('default', 'Default', True, ('low', 'high'), None),
        ('opus', 'Opus', False, ('low', 'high'), None),
        ('plain', 'Plain', False, None, None),
    ]


@sync
async def test_status_is_checked_again_only_on_refresh(monkeypatch, claude):
    assert (await direct.status({'provider': 'claude'}))['provider']['signed_in'] is True
    monkeypatch.setenv('FAKE_CLAUDE_AUTH', '{"loggedIn": false}')
    assert (await direct.status({'provider': 'claude'}))['provider']['signed_in'] is True
    body = await direct.status({'provider': 'claude', 'refresh': True})
    assert body['provider']['signed_in'] is False and body['capabilities'] is None


@sync
async def test_refresh_gives_a_refused_sign_in_another_chance(claude):
    STATUS.mark_rejected('claude')
    assert (await direct.status({'provider': 'claude'}))['provider']['signed_in'] is False
    assert (await direct.status({'provider': 'claude', 'refresh': True}))['provider']['signed_in'] is True


@sync
async def test_codex_lists_every_page_of_models(monkeypatch, tmp_path):
    log = use_fixture(monkeypatch, tmp_path, [
        {'replay': 'expect', 'method': 'model/list'}, {'id': '@', 'result': {'data': [{'id': 'a'}], 'nextCursor': 'more'}},
        {'replay': 'expect', 'method': 'model/list'}, {'id': '@', 'result': {'data': [{'id': 'b'}], 'nextCursor': None}},
    ])
    server = AppServer()
    assert [m.id for m in await CodexProvider(server).models()] == ['a', 'b']
    assert [m['params'] for m in sent(log, 'model/list')] == [{}, {'cursor': 'more'}]
    await server.close()


@sync
async def test_a_session_that_cannot_be_resumed_has_its_own_code(monkeypatch):
    class Gone:
        key = 'claude'

        async def status(self):
            return SimpleNamespace(status='ready')

        async def open_session(self, conv, resume_ref):
            raise RuntimeError('No conversation found')

    monkeypatch.setattr(direct, 'provider_for', lambda key: Gone())

    async def send(kind, id, **body):
        pass

    def body(ref, seen):
        history = [{'role': 'user', 'text': 'a'}, {'role': 'bt', 'text': 'b'}, {'role': 'user', 'text': 'c'}]
        return {'id': 't', 'body': {
            'provider': 'claude', 'session_id': 's', 'history': history, 'revision': 3, 'seen_revision': seen, 'resume_ref': ref,
        }}

    assert (await direct.start_turn(body('gone', 2), send))['code'] == 'resume_failed'
    assert (await direct.start_turn(body(None, 0), send))['code'] == 'crashed'


@sync
async def test_codex_lists_its_models(monkeypatch, tmp_path):
    use_fixture(monkeypatch, tmp_path, [
        {'replay': 'expect', 'method': 'model/list'},
        {'id': '@', 'result': {'data': [{
            'id': 'gpt-x', 'displayName': 'GPT-X', 'isDefault': True, 'hidden': False,
            'supportedReasoningEfforts': [{'reasoningEffort': 'low'}, {'reasoningEffort': 'high'}],
        }, {'id': 'old', 'displayName': 'Old', 'isDefault': False, 'hidden': True, 'supportedReasoningEfforts': []}], 'nextCursor': None}},
    ])
    server = AppServer()
    models = await CodexProvider(server).models()
    assert models == [Model('gpt-x', 'GPT-X', True, efforts=('low', 'high'))]
    await server.close()


@sync
async def test_codex_sign_in_over_the_pipe(monkeypatch, tmp_path):
    from bt.llm import codex_login
    use_fixture(monkeypatch, tmp_path, [
        {'replay': 'expect', 'method': 'account/login/start'},
        {'id': '@', 'result': {'loginId': 'l1', 'userCode': 'ABCD-1234', 'verificationUrl': 'https://auth.example.invalid'}},
    ])
    server = AppServer()
    monkeypatch.setattr(direct, 'CODEX_LOGIN', codex_login.CodexLogin(server))
    assert await direct.auth({'provider': 'codex', 'action': 'poll'}) == {'code': 'not_started'}
    started = await direct.auth({'provider': 'codex', 'action': 'start'})
    assert started['user_code'] == 'ABCD-1234' and started['state'] == 'pending'
    assert (await direct.auth({'provider': 'codex', 'action': 'poll'})) == started
    assert (await direct.auth({'provider': 'codex', 'action': 'cancel'}))['state'] == 'failed'
    assert await direct.auth({'provider': 'claude', 'action': 'start'}) == {'code': 'unsupported'}
    await server.close()


def test_the_fake_clis_are_the_ones_found():
    assert os.environ['BT_CLAUDE_BIN'] == str(FAKES / 'claude') and CODEX.is_dir()


# -- what fits --

READER = {'name': 'bt_conversation_read', 'description': 'Read.', 'parameters': {'type': 'object', 'properties': {}}}


def ticket(texts, seen=0, revision=None, **changes):
    history = [{'role': 'user' if i % 2 == 0 else 'bt', 'text': t} for i, t in enumerate(texts)]
    return {'provider': 'claude', 'session_id': 's', 'history': history, 'revision': revision or len(texts),
            'seen_revision': seen, 'model': 'opus', 'tools': [], **changes}


class Windowed:
    """A provider whose models say how much they hold."""
    key = 'claude'

    def __init__(self, context):
        self.context, self.controls, self.observed = context, Controls(), Observed()

    async def status(self):
        return SimpleNamespace(status='ready', installed=True, signed_in=True, version='1', account=1, account_label=None, message=None)

    async def models(self):
        return [Model('opus', 'Opus', True, context=self.context, native='claude-opus')]


@sync
async def test_the_note_offers_the_reader_only_when_the_app_does(monkeypatch):
    # 60 messages, of which the ticket brings the last three.
    body = ticket(['a', 'b', 'c'], revision=60)
    without = direct._parse(body).preamble(None)
    assert '57 messages were left out to save space.' in without and 'bt_conversation_read' not in without
    offered = direct._parse(body | {'tools': [READER]}).preamble(None)
    assert 'Read one with bt_conversation_read(at=N, count=1) at message 57, 56' in offered
    seen = direct._parse(body | {'seen_revision': 40}).preamble(None)
    assert '17 messages were left out' in seen


@sync
async def test_what_does_not_fit_is_found_before_the_message_is_reserved(monkeypatch):
    def fit(window, **changes):
        monkeypatch.setattr(direct, 'provider_for', lambda key: Windowed(window))
        capabilities._LISTED.clear()
        return direct.fit({'provider': 'claude', 'model': 'opus', 'text': 'x' * 30_000, 'context': None, 'tools': [], **changes})

    small = await fit(20_000)
    assert small['fits'] is False and small['window'] == 20_000 and small['needed'] > 26_000
    assert (await fit(200_000))['fits'] is True
    assert (await fit(None))['window'] == 128_000
    assert (await fit(200_000, context='y' * 600_000))['fits'] is False
    assert (await fit(200_000, tools=[READER | {'description': 'z' * 600_000}]))['fits'] is False
    assert await fit(200_000, model='gone') == {'code': 'unsupported_model'}
    assert await fit(200_000, text=3) == {'code': 'invalid'}


@sync
async def test_a_context_size_a_turn_reported_counts_when_the_list_has_none(monkeypatch):
    provider = Windowed(None)
    provider.observed.note_window('claude-opus', 1_000_000)
    monkeypatch.setattr(direct, 'provider_for', lambda key: provider)
    capabilities._LISTED.clear()
    room = await direct.fit({'provider': 'claude', 'model': 'opus', 'text': 'Hi', 'context': None, 'tools': []})
    assert room['window'] == 1_000_000


@sync
async def test_a_small_window_trims_history_and_never_the_message(monkeypatch):
    asked = []

    class Session:
        native_ref = None
        async def start_turn(self, turn, io):
            asked.append(turn)
        async def events(self):
            yield TextDelta('i', 0, 'ok')
            yield TurnEnd('completed')
        async def close(self):
            pass

    class Small(Windowed):
        async def open_session(self, conv, ref):
            return Session()

    async def send(*args, **kwargs):
        pass

    monkeypatch.setattr(direct, 'provider_for', lambda key: Small(30_000))
    texts = [f'{i} ' + 'h' * 6_000 for i in range(11)]
    texts[-1] = 'NOW ' + 'n' * 9_000
    ended = await direct.start_turn({'id': 't', 'body': ticket(texts)}, send)
    assert ended['status'] == 'completed'
    assert asked[0].text == texts[-1]
    assert '9 hhh' in asked[0].preamble and '5 hhh' not in asked[0].preamble and 'left out' in asked[0].preamble


# -- Firefly's memories and skills --

@sync
async def test_what_firefly_says_of_its_library_reaches_the_model(monkeypatch):
    monkeypatch.setattr(system_prompt, 'CONFIG', config.get_config())  # it's read once, before these tests' environment
    body = {'provider': 'claude', 'session_id': 's1', 'revision': 1, 'seen_revision': 0, 'history': [{'role': 'user', 'text': 'Hi'}]}
    start = direct._parse(body | {'library': 'Stored memories matching this request. coffee: black'})
    assert 'coffee: black' in direct._input(start, {'context': None}, ()).note
    assert direct._input(direct._parse(body), {'context': None}, ()).note
    with pytest.raises(ValueError):
        direct._parse(body | {'library': 'coffee: black', 'temporary': True})
    prompt = system_prompt.render_system_prompt(surface='text')
    assert 'No tools are available.' not in prompt and 'no stored memories' not in prompt
    assert system_prompt.MAC_TOOLS in prompt and 'environment_report' not in prompt
