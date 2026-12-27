import asyncio
import functools
import sqlite3

import pytest

from bt.llm import sessions
from bt.llm.provider import Conversation, Failure, TextDelta, ToolItem, TurnEnd, TurnFailed, TurnIO
from bt.llm.sessions import SessionManager
from bt.llm.tokens import TOKENS
from bt.llm.turns import answer_turn
from bt.transcript.store import TranscriptStore
from fakes.provider import FakeProvider


def sync(fn):
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        return asyncio.run(fn(*a, **kw))
    return wrapper


def _reply(text):
    return [TextDelta('m1', 0, text), TurnEnd('completed')]


@pytest.fixture
def db():
    store = TranscriptStore(':memory:')
    yield store
    store.close()


def _install(monkeypatch, *script, idle_secs=120.0):
    provider = FakeProvider(script, key='claude')
    manager = SessionManager({'claude': provider}, idle_secs=idle_secs)
    monkeypatch.setattr(sessions, 'SESSIONS', manager)
    return provider, manager


async def _ask(db, sid, text, tools=()):
    conv = Conversation(sid, None, tuple({'type': 'function', 'function': {'name': n}} for n in tools))
    return await answer_turn(sid, text, None, conv, TurnIO(), None, store=db)


@sync
async def test_second_turn_reuses_the_live_session(monkeypatch, db):
    provider, manager = _install(monkeypatch, _reply('One'), _reply('Two'))
    sid = db.new_session()
    assert (await _ask(db, sid, 'a')).text == 'One'
    assert (await _ask(db, sid, 'b')).text == 'Two'
    assert provider.opened == [None]
    await manager.close_all()


@sync
async def test_the_stored_reply_keeps_its_steps(monkeypatch, db):
    _, manager = _install(monkeypatch, [ToolItem('memory_search', False), *_reply('One')])
    sid = db.new_session()
    await _ask(db, sid, 'a')
    assert [t.steps for t in db.shown_history(sid)] == [(), ({'kind': 'tool', 'name': 'memory_search', 'worked': False},)]
    await manager.close_all()


@sync
async def test_idle_session_is_closed_and_resumed_by_ref(monkeypatch, db):
    provider, manager = _install(monkeypatch, _reply('One'), _reply('Two'), idle_secs=0.05)
    sid = db.new_session()
    await _ask(db, sid, 'a')
    await asyncio.sleep(0.1)
    assert provider.sessions[0].closed
    stored = db.native_ref(sid, 'claude')
    assert stored == 'ref-1'
    await _ask(db, sid, 'b')
    assert provider.opened == [None, stored]
    await manager.close_all()


@sync
async def test_first_claude_turn_gets_the_history_preamble(monkeypatch, db):
    provider, manager = _install(monkeypatch, _reply('One'), _reply('Two'))
    sid = db.new_session()
    db.add_turn(sid, 'user', 'earlier question')
    db.add_turn(sid, 'bt', 'earlier answer')
    await _ask(db, sid, 'now')
    assert 'earlier question' in provider.turns[0].preamble
    assert 'earlier answer' in provider.turns[0].preamble
    assert 'now' not in provider.turns[0].preamble
    await _ask(db, sid, 'again')
    assert provider.turns[1].preamble is None
    await manager.close_all()


@sync
async def test_stale_resume_falls_back_to_a_fresh_session(monkeypatch, db):
    stale = [TurnEnd('failed', Failure('other', 'error_during_execution', True))]
    provider, manager = _install(monkeypatch, stale, _reply('Fresh'))
    sid = db.new_session()
    db.add_turn(sid, 'user', 'earlier question')
    db.set_native_ref(sid, 'claude', 'gone')
    result = await _ask(db, sid, 'now')
    assert result.text == 'Fresh'
    assert provider.opened == ['gone', None]
    assert provider.sessions[0].closed
    assert 'earlier question' in provider.turns[1].preamble
    assert db.native_ref(sid, 'claude') == 'ref-2'
    await manager.close_all()


@sync
async def test_second_failure_after_retry_raises(monkeypatch, db):
    fail = [TurnEnd('failed', Failure('other', 'x', True))]
    provider, manager = _install(monkeypatch, fail, fail)
    sid = db.new_session()
    db.set_native_ref(sid, 'claude', 'gone')
    with pytest.raises(TurnFailed):
        await _ask(db, sid, 'now')
    assert provider.opened == ['gone', None]
    await manager.close_all()


@sync
async def test_usage_limit_is_not_retried(monkeypatch, db):
    limited = [TurnEnd('failed', Failure('usage_limit', 'limit', True, None))]
    provider, manager = _install(monkeypatch, limited)
    sid = db.new_session()
    db.set_native_ref(sid, 'claude', 'kept')
    with pytest.raises(TurnFailed):
        await _ask(db, sid, 'now')
    assert provider.opened == ['kept']
    assert db.native_ref(sid, 'claude') == 'kept'
    await manager.close_all()


@sync
async def test_changed_client_tools_reopen_the_session(monkeypatch, db):
    provider, manager = _install(monkeypatch, _reply('One'), _reply('Two'))
    sid = db.new_session()
    await _ask(db, sid, 'a', tools=['calendar_list'])
    await _ask(db, sid, 'b', tools=['reminders_list'])
    assert len(provider.opened) == 2
    assert provider.sessions[0].closed
    await manager.close_all()


@sync
async def test_dead_session_is_reopened(monkeypatch, db):
    provider, manager = _install(monkeypatch, _reply('One'), _reply('Two'))
    sid = db.new_session()
    await _ask(db, sid, 'a')
    provider.sessions[0].dead = True
    assert (await _ask(db, sid, 'b')).text == 'Two'
    assert provider.opened == [None, 'ref-1']
    await manager.close_all()


@sync
async def test_close_all_closes_live_sessions(monkeypatch, db):
    provider, manager = _install(monkeypatch, _reply('One'))
    sid = db.new_session()
    await _ask(db, sid, 'a')
    await manager.close_all()
    assert provider.sessions[0].closed


@sync
async def test_failure_on_a_reused_session_is_not_retried(monkeypatch, db):
    fail = [TurnEnd('failed', Failure('other', 'x', True))]
    provider, manager = _install(monkeypatch, _reply('One'), fail)
    sid = db.new_session()
    await _ask(db, sid, 'a')
    with pytest.raises(TurnFailed):
        await _ask(db, sid, 'b')
    assert provider.opened == [None]
    assert db.native_ref(sid, 'claude') == 'ref-1'
    await manager.close_all()


@sync
async def test_resumed_failure_after_a_tool_is_not_retried(monkeypatch, db):
    fail = [ToolItem('calendar_create'), TurnEnd('failed', Failure('other', 'x', True))]
    provider, manager = _install(monkeypatch, fail)
    sid = db.new_session()
    db.set_native_ref(sid, 'claude', 'kept')
    with pytest.raises(TurnFailed):
        await _ask(db, sid, 'now')
    assert provider.opened == ['kept']
    assert db.native_ref(sid, 'claude') == 'kept'
    await manager.close_all()


@sync
async def test_cancelled_turn_closes_its_session(monkeypatch, db):
    async def endless(turn, io):
        await asyncio.Event().wait()
        yield
    provider, manager = _install(monkeypatch, endless, _reply('Two'))
    sid = db.new_session()
    db.set_native_ref(sid, 'claude', 'kept')
    task = asyncio.create_task(_ask(db, sid, 'a'))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert provider.sessions[0].closed
    assert (await _ask(db, sid, 'b')).text == 'Two'
    assert provider.opened == ['kept', 'kept']
    await manager.close_all()


@sync
async def test_resumed_stream_that_ends_after_a_tool_is_not_retried(monkeypatch, db):
    provider, manager = _install(monkeypatch, [])
    open_session = provider.open_session

    async def open_ending(conv, resume_ref):
        session = await open_session(conv, resume_ref)

        async def ends():
            yield ToolItem('calendar_create')
        session.events = ends
        return session
    monkeypatch.setattr(provider, 'open_session', open_ending)
    sid = db.new_session()
    db.set_native_ref(sid, 'claude', 'kept')
    with pytest.raises(TurnFailed) as failed:
        await _ask(db, sid, 'now')
    assert failed.value.failure.kind == 'crashed'
    assert provider.opened == ['kept']
    assert db.native_ref(sid, 'claude') == 'kept'
    await manager.close_all()


@sync
async def test_failed_delivery_leaves_no_stale_reply_for_the_next_turn(monkeypatch, db):
    provider, manager = _install(monkeypatch, _reply('One'), _reply('Two'))
    sid = db.new_session()

    async def broken_socket(chunk):
        raise RuntimeError('socket closed')

    with pytest.raises(RuntimeError):
        await answer_turn(sid, 'a', None, Conversation(sid, None), TurnIO(), broken_socket, store=db)
    assert provider.sessions[0].closed
    assert provider.interrupted == 1
    assert (await _ask(db, sid, 'b')).text == 'Two'
    # The failed turn stored no ref, so the next turn opens a new session.
    assert provider.opened == [None, None]
    await manager.close_all()


class _StaleRefProvider(FakeProvider):
    async def open_session(self, conv, resume_ref):
        if resume_ref is not None:
            self.opened.append(resume_ref)
            raise RuntimeError('resume failed')
        return await super().open_session(conv, resume_ref)


@sync
async def test_resume_that_fails_to_open_starts_fresh(monkeypatch, db):
    provider = _StaleRefProvider([_reply('Fresh')], key='claude')
    manager = SessionManager({'claude': provider})
    monkeypatch.setattr(sessions, 'SESSIONS', manager)
    sid = db.new_session()
    db.add_turn(sid, 'user', 'earlier question')
    db.add_turn(sid, 'bt', 'earlier answer')
    db.set_native_ref(sid, 'claude', 'gone')
    assert (await _ask(db, sid, 'now')).text == 'Fresh'
    assert provider.opened == ['gone', None]
    assert 'earlier question' in provider.turns[0].preamble
    assert db.native_ref(sid, 'claude') == 'ref-2'
    await manager.close_all()


@sync
async def test_fresh_open_failure_after_a_bad_resume_raises(monkeypatch, db):
    class Broken(FakeProvider):
        async def open_session(self, conv, resume_ref):
            self.opened.append(resume_ref)
            raise RuntimeError('cannot start')

    provider = Broken([], key='claude')
    monkeypatch.setattr(sessions, 'SESSIONS', SessionManager({'claude': provider}))
    sid = db.new_session()
    db.set_native_ref(sid, 'claude', 'gone')
    # An open failure is a pre-output failure; with no second provider here, both count as unavailable.
    with pytest.raises(TurnFailed):
        await _ask(db, sid, 'now')
    assert provider.opened == ['gone', None]
    assert db.native_ref(sid, 'claude') is None


@sync
async def test_ref_write_failure_keeps_the_reply(monkeypatch, db):
    _, manager = _install(monkeypatch, _reply('One'))
    sid = db.new_session()

    def broken(*args):
        raise sqlite3.OperationalError('database is locked')
    monkeypatch.setattr(db, 'set_native_ref', broken)
    assert (await _ask(db, sid, 'a')).text == 'One'
    await manager.close_all()


@sync
async def test_preamble_is_not_capped_at_200_turns(monkeypatch, db):
    provider, manager = _install(monkeypatch, _reply('One'))
    sid = db.new_session()
    for i in range(250):
        db.add_turn(sid, 'user' if i % 2 == 0 else 'bt', f'turn-{i}')
    await _ask(db, sid, 'a')
    assert 'turn-0\n' in provider.turns[0].preamble
    await manager.close_all()


@sync
async def test_dropping_a_session_revokes_its_mcp_token(monkeypatch, db):
    from bt.llm.tokens import TOKENS

    provider, manager = _install(monkeypatch, _reply('One'), idle_secs=0.05)
    sid = db.new_session()
    await _ask(db, sid, 'a')
    token = TOKENS.issue(sid)
    assert TOKENS.resolve(token).session_id == sid
    await asyncio.sleep(0.1)
    assert TOKENS.resolve(token) is None
    await manager.close_all()


@sync
async def test_turn_end_cancels_pending_requests(monkeypatch, db):
    from bt.approvals import APPROVALS

    monkeypatch.setattr(APPROVALS, '_store', db)
    sid = db.new_session()
    answers = []

    # Like Claude's can_use_tool, the ask runs outside the turn's own task.
    async def asks_forever(turn, io):
        answers.append(asyncio.create_task(APPROVALS.ask(sid, 'claude', 'Bash', 'Bash')))
        await asyncio.Event().wait()
        yield TurnEnd('completed')

    provider, manager = _install(monkeypatch, asks_forever)
    seen = []
    stop = APPROVALS.listen(lambda event, row: seen.append((event, row.status)))
    turn = asyncio.create_task(_ask(db, sid, 'go'))
    for _ in range(100):
        if db.pending_requests():
            break
        await asyncio.sleep(0.01)
    [row] = db.pending_requests()
    turn.cancel()
    await asyncio.gather(turn, return_exceptions=True)
    stop()
    assert db.get_request(row.id).status == 'cancelled'
    assert ('resolved', 'cancelled') in seen
    assert (await answers[0]).decision == 'cancel'
    await manager.close_all()


@sync
async def test_turn_end_still_releases_when_cancelling_requests_fails(monkeypatch, db):
    from bt.approvals import APPROVALS
    from bt.llm import turns

    def broken(conversation_id):
        raise RuntimeError('database is locked')

    monkeypatch.setattr(APPROVALS, 'cancel_for', broken)
    provider, manager = _install(monkeypatch, _reply('One'))
    sid = db.new_session()
    assert (await _ask(db, sid, 'a')).text == 'One'
    assert sid not in turns.LIVE
    await manager.close_all()


@sync
async def test_acquire_waits_for_an_idle_close_of_the_same_conversation(db):
    events = []

    class SlowClose:
        native_ref = 'ref'
        dead = False

        async def close(self):
            events.append('close-start')
            await asyncio.sleep(0.2)
            events.append('close-end')

    class Provider:
        key = 'codex'

        async def open_session(self, conv, ref):
            events.append(f'open:{ref}')
            return SlowClose()

    manager = SessionManager({'codex': Provider()}, idle_secs=0.01)
    sid = db.new_session()
    db.set_native_ref(sid, 'codex', 'ref')
    await manager.acquire(Conversation(sid, None), 'codex', store=db)
    manager.release(sid)
    while 'close-start' not in events:
        await asyncio.sleep(0.005)
    await manager.acquire(Conversation(sid, None), 'codex', store=db)
    assert events == ['open:ref', 'close-start', 'close-end', 'open:ref']
    await manager.close_all()


# ---- phase 5: last-seen markers drive the handoff ----

from dataclasses import replace as _replace

from bt import config as config_mod


def _use(monkeypatch, provider='claude', local=False):
    monkeypatch.setattr(config_mod, '_config', _replace(config_mod.get_config(), provider=provider, local=local))


def _install_two(monkeypatch, claude_script, codex_script):
    claude = FakeProvider(claude_script, key='claude')
    codex = FakeProvider(codex_script, key='codex')
    manager = SessionManager({'claude': claude, 'codex': codex})
    monkeypatch.setattr(sessions, 'SESSIONS', manager)
    return claude, codex, manager


@sync
async def test_same_provider_gets_no_preamble_after_its_own_reply(monkeypatch, db):
    _use(monkeypatch)
    provider, manager = _install(monkeypatch, _reply('One'), _reply('Two'))
    sid = db.new_session()
    await _ask(db, sid, 'a')
    await _ask(db, sid, 'b')
    assert provider.turns[1].preamble is None
    await manager.close_all()


@sync
async def test_switch_back_sends_only_unseen_turns(monkeypatch, db):
    claude, codex, manager = _install_two(monkeypatch, [_reply('A1'), _reply('A3')], [_reply('C2')])
    sid = db.new_session()
    _use(monkeypatch, 'claude')
    await _ask(db, sid, 'u1')
    _use(monkeypatch, 'codex')
    await _ask(db, sid, 'u2')
    assert 'u1' in codex.turns[0].preamble and 'A1' in codex.turns[0].preamble
    _use(monkeypatch, 'claude')
    await _ask(db, sid, 'u3')
    preamble = claude.turns[1].preamble
    assert preamble.startswith('Since you last answered')
    assert 'Pilot: u2' in preamble and 'BT: C2' in preamble
    assert 'u1' not in preamble and 'A1' not in preamble and 'u3' not in preamble
    await manager.close_all()


@sync
async def test_failure_before_output_does_not_move_the_marker(monkeypatch, db):
    _use(monkeypatch)
    failed = [TurnEnd('failed', Failure('other', 'boom', True))]
    provider, manager = _install(monkeypatch, _reply('One'), failed, _reply('Three'))
    sid = db.new_session()
    first = await _ask(db, sid, 'a')
    with pytest.raises(TurnFailed):
        await _ask(db, sid, 'b')
    assert db.seen_turn(sid, 'claude') == first.turn_id
    await _ask(db, sid, 'c')
    assert 'Pilot: b' in provider.turns[2].preamble
    await manager.close_all()


@sync
async def test_failure_after_output_moves_the_marker_to_the_message(monkeypatch, db):
    _use(monkeypatch)
    partial = [TextDelta('m1', 0, 'half'), TurnEnd('failed', Failure('other', 'boom', True))]
    provider, manager = _install(monkeypatch, _reply('One'), partial, _reply('Three'))
    sid = db.new_session()
    await _ask(db, sid, 'a')
    with pytest.raises(TurnFailed):
        await _ask(db, sid, 'b')
    b = [t for t in db.history(sid) if t.text == 'b'][0]
    assert db.seen_turn(sid, 'claude') == b.id
    await _ask(db, sid, 'c')
    assert provider.turns[2].preamble is None
    await manager.close_all()


@sync
async def test_reply_is_stored_once_with_its_provider(monkeypatch, db):
    _use(monkeypatch)
    _, manager = _install(monkeypatch, _reply('One'))
    sid = db.new_session()
    result = await _ask(db, sid, 'a')
    history = db.history(sid)
    assert [(t.role, t.text) for t in history] == [('user', 'a'), ('bt', 'One')]
    assert history[-1].compute == 'claude' and history[-1].id == result.turn_id
    assert db.seen_turn(sid, 'claude') == result.turn_id
    await manager.close_all()


@sync
async def test_stale_ref_on_first_turn_sends_recent_history(monkeypatch, db):
    _use(monkeypatch)
    stale = [TurnEnd('failed', Failure('crashed', 'gone', False))]
    provider, manager = _install(monkeypatch, stale, _reply('Fresh'))
    sid = db.new_session()
    db.add_turn(sid, 'user', 'early')
    seen = db.add_turn(sid, 'bt', 'early reply')
    db.set_native_ref(sid, 'claude', 'r-old', seen_turn_id=seen.id)
    await _ask(db, sid, 'now')
    assert provider.turns[0].preamble is None
    assert provider.turns[1].preamble.startswith('Earlier in this conversation')
    assert 'early reply' in provider.turns[1].preamble
    await manager.close_all()


@sync
async def test_stale_ref_on_open_sends_recent_history(monkeypatch, db):
    _use(monkeypatch)
    provider = _StaleRefProvider([_reply('Fresh')], key='claude')
    manager = SessionManager({'claude': provider})
    monkeypatch.setattr(sessions, 'SESSIONS', manager)
    sid = db.new_session()
    db.add_turn(sid, 'user', 'early')
    seen = db.add_turn(sid, 'bt', 'early reply')
    db.set_native_ref(sid, 'claude', 'gone', seen_turn_id=seen.id)
    await _ask(db, sid, 'now')
    assert provider.turns[0].preamble.startswith('Earlier in this conversation')
    await manager.close_all()


@sync
async def test_local_mode_sends_no_preamble(monkeypatch, db):
    _use(monkeypatch, local=True)
    provider = FakeProvider([_reply('1'), _reply('2')], key='ollama')
    manager = SessionManager({'ollama': provider})
    monkeypatch.setattr(sessions, 'SESSIONS', manager)
    sid = db.new_session()
    db.add_turn(sid, 'user', 'early')
    await _ask(db, sid, 'a')
    await _ask(db, sid, 'b')
    assert [t.preamble for t in provider.turns] == [None, None]
    await manager.close_all()


@sync
async def test_first_switch_into_long_conversation_points_at_the_reader(monkeypatch, db):
    claude, codex, manager = _install_two(monkeypatch, [], [_reply('C')])
    sid = db.new_session()
    last = None
    for i in range(300):
        last = db.add_turn(sid, 'user' if i % 2 == 0 else 'bt', ('FIRST ' if i == 0 else f't{i} ') + 'x' * 994)
    db.set_native_ref(sid, 'claude', 'r', seen_turn_id=last.id)
    _use(monkeypatch, 'codex')
    await _ask(db, sid, 'now')
    preamble = codex.turns[0].preamble
    assert len(preamble.encode()) <= 64_000
    assert 'FIRST' in preamble
    assert 'messages were left out to save space. Read one with bt_conversation_read(at=N, count=1) at message ' in preamble
    await manager.close_all()


# ---- phase 5: choosing the provider, the ask phrase, and fallback ----

from bt.llm.provider import BothUnavailable, Fallback
from bt.llm.turns import ask_override

LIMIT = Failure('usage_limit', 'limited', True, reset_at=1_900_000_000.0)


def _fails(failure):
    return [TurnEnd('failed', failure)]


async def _say(db, sid, text, provider=None, events=None):
    async def on_fallback(fb):
        events.append(('fallback', fb))

    async def on_delta(chunk):
        events.append(('delta', chunk))

    io = TurnIO(on_fallback=on_fallback if events is not None else None)
    return await answer_turn(sid, text, None, Conversation(sid, None), io,
                             on_delta if events is not None else None, store=db, provider=provider)


@pytest.mark.parametrize('text, expected', [
    ("Ask Codex, what's up", 'codex'), ('ask claude: hi', 'claude'), ('  ASK CODEX hi', 'codex'),
    ('please ask codex', None), ('askcodex hi', None), ('Ask Codexes', None), ('ask codex', None),
])
def test_ask_override_parses_only_a_leading_phrase(text, expected):
    assert ask_override(text) == expected


@sync
async def test_provider_field_switches_and_sticks(monkeypatch, db):
    _use(monkeypatch, 'claude')
    claude, codex, manager = _install_two(monkeypatch, [], [_reply('C1'), _reply('C2')])
    sid = db.new_session()
    result = await _say(db, sid, 'a', provider='codex')
    assert result.compute == 'codex' and result.provider == 'codex'
    await _say(db, sid, 'b')
    assert len(codex.turns) == 2 and not claude.turns
    assert db.conversation_provider(sid) == ('codex', None)
    await manager.close_all()


@sync
async def test_ask_phrase_is_one_turn_only(monkeypatch, db):
    _use(monkeypatch, 'claude')
    claude, codex, manager = _install_two(monkeypatch, [_reply('A1'), _reply('A2')], [_reply('C')])
    sid = db.new_session()
    await _say(db, sid, 'hello', provider='claude')
    result = await _say(db, sid, 'ask codex, hi')
    assert result.compute == 'codex' and result.provider == 'claude'
    await _say(db, sid, 'back')
    assert len(claude.turns) == 2 and codex.turns[0].text == 'ask codex, hi'
    assert db.conversation_provider(sid) == ('claude', None)
    await manager.close_all()


@sync
async def test_fallback_runs_the_other_provider_with_its_handoff(monkeypatch, db):
    _use(monkeypatch, 'claude')
    claude, codex, manager = _install_two(monkeypatch, [_reply('A1'), _fails(LIMIT)], [_reply('C2')])
    sid = db.new_session()
    await _say(db, sid, 'first')
    events = []
    result = await _say(db, sid, 'second', events=events)
    assert events[0] == ('fallback', Fallback('claude', 'codex', LIMIT))
    assert events[1] == ('delta', 'C2')
    assert result.compute == 'codex' and result.fell_back == Fallback('claude', 'codex', LIMIT)
    assert codex.turns[0].text == 'second' and 'Pilot: first' in codex.turns[0].preamble
    assert [(t.role, t.text, t.compute) for t in db.history(sid)] == [
        ('user', 'first', None), ('bt', 'A1', 'claude'), ('user', 'second', None), ('bt', 'C2', 'codex')]
    await manager.close_all()


@sync
async def test_fallback_sticks_and_records_where_from(monkeypatch, db):
    _use(monkeypatch, 'claude')
    claude, codex, manager = _install_two(monkeypatch, [_fails(LIMIT), _reply('A3')], [_reply('C1'), _reply('C2')])
    sid = db.new_session()
    result = await _say(db, sid, 'one')
    assert db.conversation_provider(sid) == ('codex', 'claude')
    assert result.provider == 'codex' and result.fallback_from == 'claude'
    await _say(db, sid, 'two')
    assert len(codex.turns) == 2
    result = await _say(db, sid, 'three', provider='claude')
    assert result.compute == 'claude' and result.fallback_from is None
    assert db.conversation_provider(sid) == ('claude', None)
    await manager.close_all()


@sync
async def test_crash_falls_back_for_one_turn_only(monkeypatch, db):
    _use(monkeypatch, 'claude')
    crash = Failure('crashed', 'gone', False)
    claude, codex, manager = _install_two(monkeypatch, [_fails(crash)], [_reply('C')])
    sid = db.new_session()
    result = await _say(db, sid, 'one', provider='claude')
    assert result.compute == 'codex'
    assert db.conversation_provider(sid) == ('claude', None)
    await manager.close_all()


@sync
async def test_fallback_cancels_a_pending_approval(monkeypatch, db):
    from bt.approvals import APPROVALS
    monkeypatch.setattr(APPROVALS, '_store', db)
    _use(monkeypatch, 'claude')
    sid = db.new_session()
    asked = []

    async def asks_then_dies(turn, io):
        asked.append(asyncio.create_task(APPROVALS.ask(sid, 'claude', 'Bash', 'Bash')))
        for _ in range(100):
            if db.pending_requests():
                break
            await asyncio.sleep(0.01)
        yield TurnEnd('failed', Failure('crashed', 'gone', False))

    statuses = []

    async def codex_turn(turn, io):
        statuses.append([r.status for r in (db.get_request(x.id) for x in db.pending_requests())])
        yield TextDelta('m', 0, 'C')
        yield TurnEnd('completed')

    claude, codex, manager = _install_two(monkeypatch, [asks_then_dies], [codex_turn])
    await _say(db, sid, 'go')
    assert statuses == [[]]
    assert (await asked[0]).decision == 'cancel'
    await manager.close_all()


@sync
async def test_fallback_from_an_override_does_not_stick(monkeypatch, db):
    _use(monkeypatch, 'claude')
    claude, codex, manager = _install_two(monkeypatch, [_fails(LIMIT)], [_reply('C')])
    sid = db.new_session()
    db.set_conversation_provider(sid, 'codex')
    result = await _say(db, sid, 'ask claude: hi')
    assert result.compute == 'codex'
    assert db.conversation_provider(sid) == ('codex', None)
    await manager.close_all()


@sync
async def test_no_fallback_after_output(monkeypatch, db):
    _use(monkeypatch, 'claude')
    partial = [TextDelta('m', 0, 'half'), TurnEnd('failed', LIMIT)]
    claude, codex, manager = _install_two(monkeypatch, [partial], [_reply('C')])
    sid = db.new_session()
    with pytest.raises(TurnFailed) as err:
        await _say(db, sid, 'x')
    assert err.value.provider == 'claude'
    assert codex.opened == []
    await manager.close_all()


@sync
async def test_no_fallback_after_a_tool_ran(monkeypatch, db):
    _use(monkeypatch, 'claude')
    claude, codex, manager = _install_two(monkeypatch, [[ToolItem('memory_write'), TurnEnd('failed', LIMIT)]], [_reply('C')])
    sid = db.new_session()
    with pytest.raises(TurnFailed):
        await _say(db, sid, 'x')
    assert codex.opened == []
    await manager.close_all()


@sync
async def test_open_failure_falls_back(monkeypatch, db):
    _use(monkeypatch, 'claude')

    class Missing(FakeProvider):
        async def open_session(self, conv, resume_ref):
            raise FileNotFoundError('claude')

    codex = FakeProvider([_reply('C')], key='codex')
    manager = SessionManager({'claude': Missing([], key='claude'), 'codex': codex})
    monkeypatch.setattr(sessions, 'SESSIONS', manager)
    sid = db.new_session()
    assert (await _say(db, sid, 'x')).compute == 'codex'
    await manager.close_all()


@sync
async def test_both_unavailable_stops_without_changing_provider(monkeypatch, db):
    _use(monkeypatch, 'claude')
    auth = Failure('auth', 'signed out', False)
    claude, codex, manager = _install_two(monkeypatch, [_reply('A1'), _fails(LIMIT)], [_fails(auth)])
    sid = db.new_session()
    first = await _say(db, sid, 'one', provider='claude')
    with pytest.raises(BothUnavailable) as err:
        await _say(db, sid, 'two')
    assert list(err.value.failures.items()) == [('claude', LIMIT), ('codex', auth)]
    assert db.conversation_provider(sid) == ('claude', None)
    assert [t.role for t in db.history(sid)] == ['user', 'bt', 'user']
    assert db.seen_turn(sid, 'claude') == first.turn_id
    assert db.seen_turn(sid, 'codex') is None
    await manager.close_all()


@sync
async def test_local_mode_ignores_provider_and_phrase(monkeypatch, db):
    _use(monkeypatch, local=True)
    ollama = FakeProvider([_reply('L'), _fails(LIMIT)], key='ollama')
    codex = FakeProvider([_reply('C')], key='codex')
    manager = SessionManager({'ollama': ollama, 'codex': codex})
    monkeypatch.setattr(sessions, 'SESSIONS', manager)
    sid = db.new_session()
    result = await _say(db, sid, 'ask codex hi', provider='codex')
    assert result.compute == 'ollama' and result.provider == 'ollama'
    with pytest.raises(TurnFailed):
        await _say(db, sid, 'again')
    assert codex.opened == []
    await manager.close_all()


# ---- review fixes ----

@sync
async def test_switching_provider_keeps_chat_grants(monkeypatch, db):
    from bt.approvals import APPROVALS
    _use(monkeypatch, 'claude')
    claude, codex, manager = _install_two(monkeypatch, [_reply('A')], [_reply('C')])
    sid = db.new_session()
    await _say(db, sid, 'one')
    monkeypatch.setattr(APPROVALS, '_granted', {(sid, 'Bash')})
    await _say(db, sid, 'ask codex, two')
    assert (sid, 'Bash') in APPROVALS._granted
    await manager.close_all()


@sync
async def test_retry_reopen_failure_still_falls_back(monkeypatch, db):
    _use(monkeypatch, 'claude')

    class FreshFails(FakeProvider):
        async def open_session(self, conv, resume_ref):
            if resume_ref is None:
                raise RuntimeError('cannot start')
            return await super().open_session(conv, resume_ref)

    codex = FakeProvider([_reply('C')], key='codex')
    manager = SessionManager({'claude': FreshFails([_fails(Failure('crashed', 'gone', False))], key='claude'), 'codex': codex})
    monkeypatch.setattr(sessions, 'SESSIONS', manager)
    sid = db.new_session()
    db.set_native_ref(sid, 'claude', 'r-old')
    assert (await _say(db, sid, 'x')).compute == 'codex'
    await manager.close_all()


@sync
async def test_cancel_after_output_moves_the_marker_to_the_message(monkeypatch, db):
    _use(monkeypatch, 'claude')

    async def streams_then_hangs(turn, io):
        yield TextDelta('m', 0, 'half')
        await asyncio.Event().wait()
        yield TurnEnd('completed')

    provider, manager = _install(monkeypatch, _reply('One'), streams_then_hangs)
    sid = db.new_session()
    await _ask(db, sid, 'a')
    events = []
    task = asyncio.create_task(_say(db, sid, 'b', events=events))
    for _ in range(100):
        if events:
            break
        await asyncio.sleep(0.01)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    b = [t for t in db.history(sid) if t.text == 'b'][0]
    assert db.seen_turn(sid, 'claude') == b.id
    await manager.close_all()


@sync
async def test_a_corrected_memory_leaves_a_live_session_too(monkeypatch, db, tmp_path):
    from bt import library
    memory = library.MemoryStore(tmp_path)
    monkeypatch.setattr(library, '_MEMORY', memory)
    memory.write('coffee', 'Drinks it black.', '')
    provider, manager = _install(monkeypatch, _reply('One'), _reply('Two'), _reply('Three'))
    sid = db.new_session()
    await _ask(db, sid, 'a')
    memory.write('tea', 'Likes tea.', '')
    await _ask(db, sid, 'b')
    assert provider.opened == [None]  # a new memory doesn't make the old prompt wrong
    memory.write('coffee', 'Quit coffee.', '')
    await _ask(db, sid, 'c')
    assert provider.opened == [None, 'ref-1']
    await manager.close_all()


@pytest.mark.parametrize('closed', [False, True])
@sync
async def test_a_memory_the_owner_edits_leaves_conversations_that_recalled_it(monkeypatch, db, tmp_path, closed):
    from bt import library
    from bt.llm import turns
    from bt.transcript.commands import Commands
    memory = library.MemoryStore(tmp_path)
    monkeypatch.setattr(library, '_MEMORY', memory)
    memory.write('coffee', 'How they drink it.', 'Black.')
    provider, manager = _install(monkeypatch, _reply('One'), _reply('Two'), _reply('Three'))
    sid = db.new_session()
    await _ask(db, sid, 'a')
    args = {'memory_id': 'coffee', 'revision': memory.index()[0].revision, 'description': 'How they drink it.', 'body': 'White.'}
    Commands(db).run('mac', 'r1', 'correct_memory', args)
    if closed:
        await manager.close_all()
    else:
        # A turn that was running meanwhile must not bring the old session back.
        await turns._save_ref(db, sid, 'claude', 'ref-1', None)
        assert db.native_ref(sid, 'claude') is None
    await _ask(db, sid, 'b')
    assert provider.opened == [None, None]
    await _ask(db, sid, 'c')
    assert provider.opened == [None, None]
    await manager.close_all()


@pytest.mark.parametrize('then', ['live', 'closed', 'disk is back'])
@sync
async def test_a_session_from_before_an_edit_reached_its_file_is_not_used_again(monkeypatch, db, tmp_path, then):
    from bt import library
    from bt.transcript import memory_edits
    from bt.transcript.commands import Commands
    from bt.transcript.direct import DirectError

    def full(*args):
        raise OSError('disk full')

    memory = library.MemoryStore(tmp_path)
    monkeypatch.setattr(library, '_MEMORY', memory)
    memory.write('coffee', 'How they drink it.', 'Black.')
    provider, manager = _install(monkeypatch, *[_reply(str(n)) for n in range(3)])
    sid = db.new_session()
    args = {'memory_id': 'coffee', 'revision': memory.index()[0].revision, 'description': 'How they drink it.', 'body': 'White.'}
    with monkeypatch.context() as broken:
        broken.setattr(library, 'write_atomic', full)
        with pytest.raises(DirectError):
            Commands(db).run('mac', 'r1', 'correct_memory', args)
        if then != 'disk is back':
            await _ask(db, sid, 'how do I take my coffee')
    if then == 'disk is back':
        await _ask(db, sid, 'how do I take my coffee')
        assert memory.read('coffee').body == 'White.'  # the turn tried the write again
    else:
        memory_edits.recover(db)
    assert 'Black.' in provider.turns[0].note  # recalled while the file had the old words
    assert db.native_ref(sid, 'claude') is None
    if then == 'closed':
        await manager.close_all()
    await _ask(db, sid, 'and now?')
    assert provider.opened == [None, None]
    await _ask(db, sid, 'and again?')
    assert provider.opened == [None, None]  # opened after the write, so it stays
    assert db.native_ref(sid, 'claude') == 'ref-2'
    await manager.close_all()


@pytest.mark.parametrize('ref', [None, 'gone'])
@sync
async def test_a_replacement_that_cannot_open_ends_the_chats_token(monkeypatch, db, ref):
    provider, manager = _install(monkeypatch, _reply('One'))
    sid = db.new_session()
    await _ask(db, sid, 'a')
    token = TOKENS.issue(sid)
    db.set_native_ref(sid, 'claude', ref)

    async def broken(conv, resume_ref):
        raise OSError('no CLI')
    monkeypatch.setattr(provider, 'open_session', broken)
    with pytest.raises(OSError):  # another toolset needs a new session
        await manager.acquire(Conversation(sid, None, ({'type': 'function', 'function': {'name': 'other'}},)), 'claude', store=db)
    assert provider.sessions[0].closed and TOKENS.resolve(token) is None


@sync
async def test_a_turn_cancelled_while_its_old_session_closes_ends_the_chats_token(monkeypatch, db):
    provider, manager = _install(monkeypatch, _reply('One'))
    sid = db.new_session()
    await _ask(db, sid, 'a')
    token = TOKENS.issue(sid)
    closing = asyncio.Event()

    async def slow_close():
        closing.set()
        await asyncio.sleep(60)
    monkeypatch.setattr(provider.sessions[0], 'close', slow_close)
    other = Conversation(sid, None, ({'type': 'function', 'function': {'name': 'other'}},))
    turn = asyncio.create_task(manager.acquire(other, 'claude', store=db))
    await closing.wait()
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    assert TOKENS.resolve(token) is None


@sync
async def test_stopping_closes_every_session_at_once(monkeypatch, db):
    provider, manager = _install(monkeypatch, _reply('One'), _reply('Two'))
    for _ in range(2):
        await _ask(db, db.new_session(), 'a')
    both = asyncio.Barrier(2)
    for session in provider.sessions:
        monkeypatch.setattr(session, 'close', both.wait)
    await asyncio.wait_for(manager.close_all(), 1)
