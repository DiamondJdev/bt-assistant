import asyncio
import threading

import pytest

from bt.llm.provider import (
    Compacted, Conversation, Declined, Failure, FileStep, Reasoning, TextDelta, ToolItem, TurnEnd, TurnFailed, TurnInput, TurnIO,
)
from bt.llm.turns import run_turn
from fakes.provider import FakeProvider


def _run(script, on_delta=None, cancel_after=None):
    provider = FakeProvider(script)

    async def go():
        session = await provider.open_session(Conversation('s1', None), None)
        coro = run_turn(session, 'fake', TurnInput('hi', 'note', []), TurnIO(), on_delta=on_delta)
        if cancel_after is None:
            return await coro
        task = asyncio.create_task(coro)
        await asyncio.sleep(cancel_after)
        task.cancel()
        await task

    return provider, go


def test_run_turn_streams_text_and_returns_the_result():
    seen = []

    async def collect(chunk):
        seen.append(chunk)

    _, go = _run([[TextDelta('m1', 0, 'Hel'), TextDelta('m1', 3, 'lo'), ToolItem('memory_search'), TurnEnd('completed')]], collect)
    result = asyncio.run(go())
    assert seen == ['Hel', 'lo']
    assert (result.text, result.compute, result.tools_used) == ('Hello', 'fake', ('memory_search',))


def test_run_turn_lists_the_steps_without_what_they_held():
    _, go = _run([[
        Reasoning('r1', 'private '), Reasoning('r1', 'thought'), ToolItem('memory_search', call='c1'), ToolItem('load_skill', True),
        ToolItem('memory_search', False, 'c1'), Declined('command'), FileStep('edit', True, 'f1'), Compacted(), Reasoning('r2', 'more'),
        TextDelta('m1', 0, 'Hi'), TurnEnd('completed'),
    ]])
    result = asyncio.run(go())
    assert [(s['kind'], s['name'], s['worked']) for s in result.steps] == [
        ('reasoning', '', None), ('tool', 'memory_search', False), ('tool', 'load_skill', True), ('declined', 'command', None),
        ('file', 'edit', True), ('compacted', '', None), ('reasoning', '', None),
    ]
    assert result.tools_used == ('memory_search', 'load_skill')


def test_reply_joins_the_text_of_every_item():
    _, go = _run([[TextDelta('m1', 0, 'One.'), TextDelta('m2', 0, '\n\n'), TextDelta('m2', 2, 'Two. '), TurnEnd('completed')]])
    assert asyncio.run(go()).text == 'One.\n\nTwo.'


def test_failed_turn_raises_typed_failure():
    failure = Failure('usage_limit', 'limited', True, reset_at=1_800_000_000.0)
    _, go = _run([[TurnEnd('failed', failure)]])
    with pytest.raises(TurnFailed) as err:
        asyncio.run(go())
    assert err.value.failure == failure


def test_interrupted_turn_raises_retryable_failure():
    _, go = _run([[TurnEnd('interrupted')]])
    with pytest.raises(TurnFailed) as err:
        asyncio.run(go())
    assert err.value.failure == Failure('other', 'interrupted', True)


def test_cancelled_turn_interrupts_the_session():
    async def never(turn, io):
        yield TextDelta('m1', 0, 'x')
        await asyncio.sleep(10)

    provider, go = _run([never], cancel_after=0.05)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(go())
    assert provider.interrupted == 1


def test_prepare_turn_stores_the_user_turn_and_builds_the_note():
    from bt.llm.turns import prepare_turn
    from bt.transcript.store import TranscriptStore

    db = TranscriptStore(':memory:')
    sid = db.new_session()
    turn = asyncio.run(prepare_turn(sid, 'hello', 'Pomodoro idle', store=db))
    assert [m['role'] for m in turn.history] == ['user'] and turn.text == 'hello'
    assert f'Session {sid}, turn 1.' in turn.note and 'App context: Pomodoro idle' in turn.note
    assert db.history(sid)[0].context == 'Pomodoro idle'


def test_session_is_reusable_after_a_cancelled_turn():
    async def never(turn, io):
        yield TextDelta('m1', 0, 'x')
        await asyncio.sleep(10)

    provider = FakeProvider([never, [TextDelta('m1', 0, 'Second'), TurnEnd('completed')]])

    async def go():
        session = await provider.open_session(Conversation('s1', None), None)
        first = asyncio.create_task(run_turn(session, 'fake', TurnInput('a', 'n', []), TurnIO(), on_delta=None))
        await asyncio.sleep(0.05)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        return await run_turn(session, 'fake', TurnInput('b', 'n', []), TurnIO(), on_delta=None)

    assert asyncio.run(go()).text == 'Second'
    assert provider.interrupted == 1


def test_empty_reply_is_a_failure():
    _, go = _run([[TextDelta('m1', 0, '  '), TurnEnd('completed')]])
    with pytest.raises(TurnFailed) as err:
        asyncio.run(go())
    assert err.value.failure == Failure('other', 'The model returned an empty reply.', True)
    assert not err.value.output


def test_empty_reply_after_a_tool_reports_output():
    _, go = _run([[ToolItem('memory_write'), TurnEnd('completed')]])
    with pytest.raises(TurnFailed) as err:
        asyncio.run(go())
    assert err.value.output


def test_a_message_too_large_for_the_model_is_not_stored(monkeypatch):
    from bt.gateway.chat_ws import failure_reply
    from bt.llm import handoff, turns
    from bt.transcript.store import TranscriptStore

    db = TranscriptStore(':memory:')
    sid = db.new_session()
    db.add_turn(sid, 'user', 'earlier')
    monkeypatch.setattr(handoff, 'WINDOW_TOKENS', handoff.OUTPUT_TOKENS + 1)
    with pytest.raises(TurnFailed) as caught:
        asyncio.run(turns.answer_turn(sid, 'x' * 9_000, None, Conversation(sid, None), TurnIO(), None, store=db))
    assert caught.value.failure.kind == 'too_large' and 'shorter' in caught.value.failure.message
    assert [t.text for t in db.history(sid)] == ['earlier']
    assert failure_reply(caught.value) == (caught.value.failure.message, {})


def test_prepare_turn_reads_memories_and_skills_away_from_the_event_loop(monkeypatch):
    from bt.llm import turns
    from bt.transcript.store import TranscriptStore

    threads = []
    monkeypatch.setattr(turns, 'turn_note', lambda *args, **kwargs: threads.append(threading.current_thread()) or 'note')
    store = TranscriptStore(':memory:')
    asyncio.run(turns.prepare_turn(store.new_session(), 'hello', None, store=store))
    assert threads and threading.main_thread() not in threads
    store.close()
