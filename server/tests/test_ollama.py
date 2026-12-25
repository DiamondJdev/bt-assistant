import asyncio
from types import SimpleNamespace

from bt.library import MemoryStore
from bt.llm import ollama
from bt.personality import system_prompt
from bt.personality.system_prompt import recent_user_text, turn_note


def test_text_path_sends_session_facts(monkeypatch):
    seen = []
    async def complete(provider, messages, tools=None):
        seen.append(messages)
        return SimpleNamespace(content='Local answer', tool_calls=None)
    monkeypatch.setattr(ollama, '_complete', complete)
    history = [{'role': 'user', 'content': 'What time is it?'}]
    note = turn_note(recent_user_text(history), session_id='s1', turns=1)
    asyncio.run(ollama.respond(history, note))
    system, user = seen[0][0], seen[0][-1]
    assert system['role'] == 'system' and 'Session s1' not in system['content']
    assert user['content'].startswith('What time is it?')
    assert 'Session s1, turn 1.' in user['content']
    assert 'The current date and time is' in user['content']
    assert history[0]['content'] == 'What time is it?'


def test_text_path_recalls_memory_for_a_bare_yes(monkeypatch, tmp_path):
    store = MemoryStore(tmp_path)
    store.write('to-do-list', 'To-do list', 'Fix dinner. Do chemistry homework.')
    monkeypatch.setattr(system_prompt, 'get_memory', lambda: store)
    seen = []
    async def complete(provider, messages, tools=None):
        seen.append(messages)
        return SimpleNamespace(content='Fix dinner, then chemistry.', tool_calls=None)
    monkeypatch.setattr(ollama, '_complete', complete)
    history = [
        {'role': 'user', 'content': 'Can you read me my to-do list?'},
        {'role': 'assistant', 'content': 'Shall I proceed?'},
        {'role': 'user', 'content': 'Yes.'},
    ]
    note = turn_note(recent_user_text(history), session_id='s1', turns=2)
    asyncio.run(ollama.respond(history, note))
    assert 'Do chemistry homework.' in seen[0][-1]['content']


from dataclasses import replace

import httpx
import openai
import pytest

_REQUEST = httpx.Request('POST', 'http://test')


def _reply(content=None, tool_calls=None):
    return SimpleNamespace(content=content, tool_calls=tool_calls)


@pytest.fixture
def providers(monkeypatch):
    monkeypatch.setattr(ollama, '_PROVIDERS', {})
    calls = []
    def install(**replies):
        async def complete(provider, messages, tools=None, metrics=None):
            calls.append((provider.key, list(messages)))
            reply = replies[provider.key].pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        monkeypatch.setattr(ollama, '_complete', complete)
        return calls
    return install


def test_thinking_is_stripped_from_replies(providers):
    providers(ollama=[_reply('<think>reasoning</think>\nHello, Pilot.')])
    result = asyncio.run(ollama.respond([], 'hello'))
    assert result.text == 'Hello, Pilot.'


def test_thinking_only_reply_is_an_error(providers):
    providers(ollama=[_reply('<think>reasoning that never ends')])
    with pytest.raises(ValueError, match='empty reply'):
        asyncio.run(ollama.respond([], 'hello'))


def test_ollama_errors_are_not_retried_elsewhere(providers):
    calls = providers(ollama=[openai.APIConnectionError(request=_REQUEST)])
    with pytest.raises(openai.APIConnectionError):
        asyncio.run(ollama.respond([], 'hello'))
    assert [key for key, _ in calls] == ['ollama']


def test_provider_clients_have_bounded_timeout(providers):
    client = ollama._provider('ollama').client
    assert client.timeout == ollama.LLM_TIMEOUT_SECS and client.max_retries == 1


def test_tool_budget_final_call_forbids_more_tools(providers, monkeypatch):
    async def dispatch(name, arguments, ctx):
        return 'nothing'
    monkeypatch.setattr(ollama, 'dispatch_call', dispatch)
    call = SimpleNamespace(id='c1', function=SimpleNamespace(name='memory_search', arguments='{}'))
    seen = []
    async def complete(provider, messages, tools=None, tool_choice=None):
        seen.append((tools, tool_choice))
        return _reply('Done.') if tool_choice == 'none' else _reply(None, [call])
    monkeypatch.setattr(ollama, '_complete', complete)
    monkeypatch.setattr(ollama, 'openai_tools', lambda: [{'type': 'function'}])
    result = asyncio.run(ollama.respond([], 'loop', ctx=SimpleNamespace(used=[])))
    assert result.text == 'Done.'
    assert seen[-1] == ([{'type': 'function'}], 'none')


SERVER_TOOLS = [{'type': 'function', 'function': {'name': 'memory_search'}}]
CLIENT_TOOL = {'type': 'function', 'function': {'name': 'calendar_list_events', 'parameters': {'type': 'object'}}}


def test_streaming_forwards_deltas_and_returns_final_text(monkeypatch):
    async def stream(provider, messages, tools=None, tool_choice=None, on_text=None):
        await on_text('Hel')
        await on_text('lo')
        return _reply('Hello')
    monkeypatch.setattr(ollama, 'stream_complete', stream)
    deltas = []
    async def on_delta(text):
        deltas.append(text)
    result = asyncio.run(ollama.respond([], 'hi', on_delta=on_delta))
    assert deltas == ['Hel', 'lo'] and result.text == 'Hello'


def test_client_tool_calls_go_to_the_client(monkeypatch):
    monkeypatch.setattr(ollama, 'CONFIG', replace(ollama.CONFIG, tools_enabled=True))
    monkeypatch.setattr(ollama, 'openai_tools', lambda: list(SERVER_TOOLS))
    async def dispatch(name, arguments, ctx):
        raise AssertionError('client tools must not reach the server registry')
    monkeypatch.setattr(ollama, 'dispatch_call', dispatch)
    call = SimpleNamespace(id='c1', function=SimpleNamespace(name='calendar_list_events', arguments='{}'))
    seen = []
    async def complete(provider, messages, tools=None, tool_choice=None):
        seen.append((list(messages), tools))
        return _reply(None, [call]) if len(seen) == 1 else _reply('Nothing today.')
    monkeypatch.setattr(ollama, '_complete', complete)
    client_calls = []
    async def call_client(call_id, name, raw):
        client_calls.append((call_id, name, raw))
        return 'No events'
    ctx = SimpleNamespace(used=[])
    result = asyncio.run(ollama.respond([], 'what is on today?', ctx=ctx, client_tools=[CLIENT_TOOL], call_client=call_client))
    offered_names = [t['function']['name'] for t in seen[0][1]]
    assert offered_names == ['memory_search', 'calendar_list_events']
    assert client_calls == [('c1', 'calendar_list_events', '{}')]
    assert seen[1][0][-1] == {'role': 'tool', 'tool_call_id': 'c1', 'content': 'No events'}
    assert 'calendar_list_events' in result.tools_used


def test_client_tools_are_not_offered_without_a_tool_context(monkeypatch):
    seen_tools = []
    async def complete(provider, messages, tools=None):
        seen_tools.append(tools)
        return _reply('Hi.')
    monkeypatch.setattr(ollama, '_complete', complete)
    asyncio.run(ollama.respond([], 'hi', client_tools=[CLIENT_TOOL]))
    assert seen_tools == [None]


def test_context_goes_on_the_latest_user_message(monkeypatch):
    seen = []
    async def complete(provider, messages, tools=None):
        seen.append(messages)
        return _reply('Ready.')
    monkeypatch.setattr(ollama, '_complete', complete)
    history = [{'role': 'user', 'content': 'Start'}]
    asyncio.run(ollama.respond(history, turn_note('Start', context='Pomodoro idle')))
    assert 'App context: Pomodoro idle' in seen[0][-1]['content']
    assert 'Pomodoro idle' not in seen[0][0]['content']


def test_telemetry_records_each_model_call_and_client_tool_wait(monkeypatch):
    from bt.llm.telemetry import TurnMetrics
    monkeypatch.setattr(ollama, 'CONFIG', replace(ollama.CONFIG, tools_enabled=True))
    monkeypatch.setattr(ollama, 'openai_tools', lambda: list(SERVER_TOOLS))
    call = SimpleNamespace(id='c1', function=SimpleNamespace(name='calendar_list_events', arguments='{}'))
    rounds = []
    async def complete(provider, messages, tools=None, tool_choice=None, metrics=None):
        rounds.append(metrics)
        metrics.usage(SimpleNamespace(prompt_tokens=100 * len(rounds), completion_tokens=5))
        return _reply(None, [call]) if len(rounds) == 1 else _reply('Nothing today.')
    monkeypatch.setattr(ollama, '_complete', complete)
    async def call_client(call_id, name, raw):
        return 'No events'
    published = []
    async def on_update(snapshot):
        published.append(snapshot)
    turn = TurnMetrics('turn', on_update=on_update)
    asyncio.run(ollama.respond(
        [], 'what is on today?', ctx=SimpleNamespace(used=[]),
        client_tools=[CLIENT_TOOL], call_client=call_client, telemetry=turn,
    ))
    calls = turn.snapshot()['calls']
    assert [c['status'] for c in calls] == ['completed', 'completed']
    assert [c['prompt_tokens'] for c in calls] == [100, 200]
    assert 'tool_wait_ms' in calls[0] and 'tool_wait_ms' not in calls[1]
    assert turn.snapshot()['tool_wait_ms'] >= 0
    assert published, 'live metrics should be published after each call'
    assert 'No events' not in str(turn.snapshot())


def test_responses_always_come_from_ollama(providers):
    providers(ollama=[_reply('Local answer')])
    assert asyncio.run(ollama.respond([], 'escalate')).compute == 'ollama'


def test_session_turns_the_loop_into_provider_events(monkeypatch):
    from bt.llm.provider import Conversation, TextDelta, ToolItem, TurnEnd, TurnInput, TurnIO

    async def respond(messages, note, ctx=None, *, on_delta, on_tool, **kw):
        await on_delta('Hel')
        await on_delta('lo')
        on_tool('memory_search', False)
        await on_delta('Done')
        return None

    async def failing(messages, note, ctx=None, **kw):
        raise ValueError('secret')

    async def run(fn):
        monkeypatch.setattr(ollama, 'respond', fn)
        session = await ollama.OllamaProvider().open_session(Conversation('s1', None), None)
        await session.start_turn(TurnInput('hi', 'note', []), TurnIO())
        events = []
        async for event in session.events():
            events.append(event)
            if isinstance(event, TurnEnd):
                return events

    assert asyncio.run(run(respond)) == [
        TextDelta('m0', 0, 'Hel'), TextDelta('m0', 3, 'lo'), ToolItem('memory_search', False),
        TextDelta('m1', 0, '\n\n'), TextDelta('m1', 2, 'Done'), TurnEnd('completed'),
    ]
    failed = asyncio.run(run(failing))[-1]
    assert (failed.status, failed.failure.message, failed.failure.retryable) == ('failed', 'ValueError', True)


def test_session_drives_the_real_loop_and_reports_tools(monkeypatch):
    from bt.llm.provider import Conversation, TurnInput, TurnIO
    from bt.llm.turns import run_turn
    from bt.tools.registry import ToolContext

    monkeypatch.setattr(ollama, 'CONFIG', replace(ollama.CONFIG, tools_enabled=True))
    monkeypatch.setattr(ollama, 'openai_tools', lambda: list(SERVER_TOOLS))
    async def dispatch(name, arguments, ctx):
        return 'a memory'
    monkeypatch.setattr(ollama, 'dispatch_call', dispatch)
    call = SimpleNamespace(id='c1', function=SimpleNamespace(name='memory_search', arguments='{}'))
    replies = [_reply('Let me look.', [call]), _reply('Found it.')]
    async def stream(provider, messages, tools=None, tool_choice=None, on_text=None):
        reply = replies.pop(0)
        await on_text(reply.content)
        return reply
    monkeypatch.setattr(ollama, 'stream_complete', stream)

    async def go():
        conv = Conversation('s1', ToolContext('s1', None, None, 'text'))
        session = await ollama.OllamaProvider().open_session(conv, None)
        seen = []
        async def collect(chunk):
            seen.append(chunk)
        result = await run_turn(session, 'ollama', TurnInput('hi', 'note', []), TurnIO(), on_delta=collect)
        await session.close()
        return result, seen

    result, seen = asyncio.run(go())
    assert result.steps == ({'kind': 'tool', 'name': 'memory_search', 'worked': True},)
    assert result.tools_used == ('memory_search',)
    assert seen == ['Let me look.', '\n\n', 'Found it.']
    assert result.text == 'Let me look.\n\nFound it.'


def test_each_ollama_turn_gets_fresh_skill_state(monkeypatch):
    from bt.llm.provider import Conversation, TurnEnd, TurnInput, TurnIO
    from bt.tools.registry import ToolContext

    seen = []

    async def respond(messages, note, ctx=None, *, on_delta, on_tool, **kw):
        seen.append((set(ctx.loaded_skills), list(ctx.used)))
        ctx.loaded_skills.add('focus')
        ctx.used.append('load_skill')
        await on_delta('ok')

    monkeypatch.setattr(ollama, 'respond', respond)
    ctx = ToolContext('s1', None, None, 'text')

    async def go():
        session = await ollama.OllamaProvider().open_session(Conversation('s1', ctx), None)
        for _ in range(2):
            await session.start_turn(TurnInput('hi', 'note', []), TurnIO())
            async for event in session.events():
                if isinstance(event, TurnEnd):
                    break
        await session.close()

    asyncio.run(go())
    assert seen == [(set(), []), (set(), [])]


def _run_streamed(monkeypatch, content, finish_reason):
    from bt.llm.provider import Conversation, TurnInput, TurnIO
    from bt.llm.turns import run_turn

    async def create(**kwargs):
        async def stream():
            for text, reason in ((content, None), (None, finish_reason)):
                delta = SimpleNamespace(content=text, tool_calls=None)
                yield SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=reason)])
        return stream()
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(ollama, '_PROVIDERS', {'ollama': ollama.Endpoint('ollama', 'm', client)})

    async def go():
        session = await ollama.OllamaProvider().open_session(Conversation('s1', None), None)
        seen = []
        async def collect(chunk):
            seen.append(chunk)
        result = await run_turn(session, 'ollama', TurnInput('hi', 'note', []), TurnIO(), on_delta=collect)
        return result.text, ''.join(seen)

    return asyncio.run(go())


def test_reply_stopped_at_the_token_limit_says_so(monkeypatch):
    stored, shown = _run_streamed(monkeypatch, '1. Eggs\n2. Mi', 'length')
    assert stored == shown
    assert stored.startswith('1. Eggs\n2. Mi\n\n') and 'cut off' in stored


def test_finished_reply_is_unchanged(monkeypatch):
    assert _run_streamed(monkeypatch, '1. Eggs\n2. Milk', 'stop') == ('1. Eggs\n2. Milk', '1. Eggs\n2. Milk')


def test_thinking_that_hits_the_token_limit_is_still_an_empty_reply(monkeypatch):
    from bt.llm.provider import TurnFailed
    with pytest.raises(TurnFailed):
        _run_streamed(monkeypatch, '<think>never ends', 'length')
