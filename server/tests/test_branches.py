import asyncio
import sqlite3

import pytest
from fastapi.testclient import TestClient

from bt.gateway import chat_ws, gateway
from bt.llm.handoff import read_conversation
from bt.transcript import changes
from bt.transcript.commands import Commands
from bt.transcript.direct import DirectError, DirectTurns, Fork
from bt.transcript.store import TranscriptStore

MAC = 'mac-dev'


@pytest.fixture
def store(tmp_path):
    db = TranscriptStore(str(tmp_path / 'bt.db'))
    yield db
    db.close()


@pytest.fixture
def direct(store):
    return DirectTurns(store)


@pytest.fixture
def client(monkeypatch):
    db = TranscriptStore(':memory:')
    monkeypatch.setattr(gateway, 'store', db)
    monkeypatch.setattr(chat_ws, 'store', db)
    monkeypatch.setattr('bt.transcript.store._STORE', db)
    with TestClient(gateway.app, base_url='https://testserver') as c:
        yield c


def _talk(store, *texts):
    sid = store.new_session()
    for i, text in enumerate(texts):
        store.add_turn(sid, 'bt' if i % 2 else 'user', text)
    return sid


def _edit(store, direct, sid, at, text='edited', branch='main', request='edit', reply='new reply', ref=None):
    """Replaces the message at position `at` of a branch, and answers it."""
    turns = store.history(sid, branch_id=branch)
    fork = Fork(turns[at - 2].id if at > 1 else None)
    ticket = direct.begin(sid, request, at - 1, 'claude', text, MAC, branch, fork)
    if reply:
        direct.finish(ticket.turn_id, ticket.revision, 'completed', reply, ref)
    return ticket


def _texts(store, sid, branch=None):
    return [t.text for t in store.history(sid, branch_id=branch)]


def _refused(code, call, *args):
    with pytest.raises(DirectError) as caught:
        call(*args)
    assert caught.value.code == code
    return caught.value


def test_an_old_database_opens_unchanged_as_main(tmp_path):
    path = tmp_path / 'old.db'
    old = sqlite3.connect(path)
    old.executescript("""
        CREATE TABLE sessions (id TEXT PRIMARY KEY, started_at REAL NOT NULL, label TEXT, provider TEXT, fallback_from TEXT);
        CREATE TABLE turns (id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id), ts REAL NOT NULL,
            role TEXT NOT NULL, text TEXT NOT NULL, input_mode TEXT, compute TEXT, context TEXT);
        CREATE TABLE provider_refs (session_id TEXT NOT NULL REFERENCES sessions(id), provider TEXT NOT NULL,
            native_ref TEXT NOT NULL, updated_at REAL NOT NULL, seen_turn_id TEXT, PRIMARY KEY (session_id, provider));
        CREATE TABLE direct_turns (turn_id TEXT PRIMARY KEY REFERENCES turns(id), session_id TEXT NOT NULL,
            profile_id TEXT NOT NULL, request_id TEXT NOT NULL, requested_session TEXT NOT NULL, provider TEXT NOT NULL,
            revision INTEGER NOT NULL, resume_ref TEXT, seen_revision INTEGER NOT NULL, state TEXT NOT NULL,
            reply_id TEXT, partial TEXT, native_ref TEXT, final_revision INTEGER, UNIQUE (profile_id, request_id));
        INSERT INTO sessions VALUES ('s', 1, NULL, 'claude', NULL);
        INSERT INTO turns VALUES ('a', 's', 1, 'user', 'one', NULL, NULL, NULL), ('b', 's', 2, 'bt', 'two', NULL, 'claude', NULL);
        INSERT INTO provider_refs VALUES ('s', 'claude', 'ref', 2, 'b');
        INSERT INTO direct_turns VALUES ('a', 's', 'mac-dev', 'r', '', 'claude', 1, NULL, 0, 'completed', 'b', NULL, 'mac-ref', 2);
    """)
    old.close()
    for _ in range(2):  # opening it again changes nothing more
        store = TranscriptStore(str(path))
        assert [(t.id, t.text, t.branch_id) for t in store.history('s')] == [('a', 'one', 'main'), ('b', 'two', 'main')]
        assert (store.native_ref('s', 'claude'), store.seen_turn('s', 'claude')) == ('ref', 'b')
        assert store.active_branch('s') == 'main'
        assert store._conn.execute('SELECT session_id, provider, native_ref, updated_at, seen_turn_id FROM provider_refs').fetchall() == [
            ('s', 'claude', 'ref', 2.0, 'b')]
        store.close()
    store = TranscriptStore(str(path))
    ticket = DirectTurns(store).begin('s', 'r2', 2, 'claude', 'three', MAC)
    assert (ticket.branch_id, ticket.resume_ref, ticket.seen_revision) == ('main', 'mac-ref', 2)
    store.close()


def test_an_edit_makes_a_branch_and_keeps_the_original(store, direct):
    sid = _talk(store, 'one', 'two', 'three', 'four')
    ticket = _edit(store, direct, sid, 3)
    assert ticket.branch_id != 'main' and ticket.revision == 3
    assert [m['text'] for m in ticket.history] == ['one', 'two', 'edited']
    assert _texts(store, sid, ticket.branch_id) == ['one', 'two', 'edited', 'new reply']
    assert _texts(store, sid, 'main') == ['one', 'two', 'three', 'four']


def test_the_first_message_can_be_edited(store, direct):
    sid = _talk(store, 'one', 'two')
    ticket = _edit(store, direct, sid, 1)
    assert ticket.revision == 1 and ticket.history == ({'role': 'user', 'text': 'edited'},)
    assert _texts(store, sid, ticket.branch_id) == ['edited', 'new reply']


def test_a_branch_of_a_branch_inherits_only_its_own_path(store, direct):
    sid = _talk(store, 'one', 'two', 'three', 'four')
    second = _edit(store, direct, sid, 3).branch_id
    ticket = direct.begin(sid, 'more', 4, 'claude', 'five', MAC, second)
    direct.finish(ticket.turn_id, 5, 'completed', 'six', None)
    third = _edit(store, direct, sid, 5, text='five again', branch=second, request='edit-2').branch_id
    # Forked from a turn the second branch inherited, so nothing of the second is on its path.
    fourth = _edit(store, direct, sid, 2 + 1, text='sideways', branch=third, request='edit-3').branch_id
    assert _texts(store, sid, third) == ['one', 'two', 'edited', 'new reply', 'five again', 'new reply']
    assert _texts(store, sid, fourth) == ['one', 'two', 'sideways', 'new reply']
    assert len({'main', second, third, fourth}) == 4


def test_sending_moves_the_active_branch_and_reading_does_not(store, direct):
    sid = _talk(store, 'one', 'two', 'three', 'four')
    second = _edit(store, direct, sid, 3).branch_id
    assert store.active_branch(sid) == second
    store.history(sid, branch_id='main')
    assert _texts(store, sid) == ['one', 'two', 'edited', 'new reply']
    # Web chat and voice write to the active branch.
    store.add_turn(sid, 'user', 'from the web')
    assert _texts(store, sid, second)[-1] == 'from the web' and _texts(store, sid, 'main')[-1] == 'four'
    assert [m['content'] for m in store.as_chat_messages(sid)][-2:] == ['new reply', 'from the web']
    ticket = direct.begin(sid, 'back', 4, 'claude', 'on main', MAC, 'main')
    assert store.active_branch(sid) == 'main' and _texts(store, sid)[-1] == 'on main'
    direct.cancel(ticket.turn_id)


def test_one_open_turn_across_branches_and_a_late_finish_lands_on_its_own(store, direct):
    sid = _talk(store, 'one', 'two', 'three', 'four')
    ticket = _edit(store, direct, sid, 3, reply=None)
    assert _refused('busy', direct.begin, sid, 'other', 4, 'claude', 'hi', MAC, 'main').revision == 4
    with pytest.raises(RuntimeError, match='busy'), store.conversation(sid):
        pass
    receipt = direct.finish(ticket.turn_id, 3, 'completed', 'late', None)
    assert (receipt.branch_id, receipt.revision) == (ticket.branch_id, 4)
    assert _texts(store, sid, ticket.branch_id)[-1] == 'late' and _texts(store, sid, 'main')[-1] == 'four'


def test_a_repeated_edit_makes_one_branch(store, direct):
    sid = _talk(store, 'one', 'two', 'three', 'four')
    fork = Fork(store.history(sid)[1].id)
    args = (sid, 'r', 2, 'claude', 'edited', MAC, 'main', fork)
    ticket = direct.begin(*args)
    assert direct.begin(*args) == ticket
    direct.finish(ticket.turn_id, 3, 'completed', 'reply', None)
    assert direct.begin(*args).branch_id == ticket.branch_id
    assert store._conn.execute('SELECT COUNT(*) FROM branches').fetchone() == (1,)
    # The same id for a plain send, or for the same text elsewhere, is another message.
    _refused('conflict', direct.begin, sid, 'r', 2, 'claude', 'edited', MAC, 'main')
    _refused('conflict', direct.begin, sid, 'r', 0, 'claude', 'edited', MAC, 'main', Fork(None))


def test_a_fork_must_replace_a_message_on_the_named_branch(store, direct):
    sid = _talk(store, 'one', 'two', 'three', 'four')
    turns = store.history(sid)
    second = _edit(store, direct, sid, 3).branch_id
    before = store._conn.execute('SELECT COUNT(*) FROM branches').fetchone()
    for code, revision, branch, turn in (
        ('not_found', 3, second, turns[2].id),  # only on main
        ('not_found', 1, 'main', 'missing'),
        ('not_found', 1, 'missing', turns[0].id),
        ('conflict', 1, 'main', turns[1].id),  # says it is somewhere else
        ('invalid', 4, 'main', turns[3].id),  # nothing after it to replace
    ):
        _refused(code, direct.begin, sid, 'bad', revision, 'claude', 'x', MAC, branch, Fork(turn))
    _refused('not_found', direct.begin, '', 'bad', 0, 'claude', 'x', MAC, 'main', Fork(None))
    assert store._conn.execute('SELECT COUNT(*) FROM branches').fetchone() == before


def test_resume_references_stay_on_their_branch(store, direct):
    sid = _talk(store, 'one', 'two')
    main = direct.begin(sid, 'm', 2, 'claude', 'three', MAC)
    direct.finish(main.turn_id, 3, 'completed', 'four', 'main-ref')
    store.set_native_ref(sid, 'claude', 'firefly-main', store.history(sid)[-1].id)
    edited = _edit(store, direct, sid, 3, ref='branch-ref')
    assert (edited.resume_ref, edited.seen_revision) == (None, 0)
    assert store.native_ref(sid, 'claude') is None and store.seen_turn(sid, 'claude') is None
    store.set_native_ref(sid, 'claude', 'firefly-branch', store.history(sid)[-1].id)
    again = direct.begin(sid, 'm2', 4, 'claude', 'five', MAC, 'main')
    assert (again.resume_ref, again.seen_revision) == ('main-ref', 4)
    assert store.native_ref(sid, 'claude') == 'firefly-main'
    direct.cancel(again.turn_id)
    other = direct.begin(sid, 'b2', 4, 'claude', 'five', MAC, edited.branch_id)
    assert (other.resume_ref, other.seen_revision) == ('branch-ref', 4)
    assert store.native_ref(sid, 'claude') == 'firefly-branch'


def test_status_is_about_one_branch(store, direct):
    sid = _talk(store, 'one', 'two', 'three', 'four', 'five', 'six')
    ticket = _edit(store, direct, sid, 3, reply=None)
    here = direct.status(MAC, session_id=sid)
    assert (here.branch_id, here.revision, here.ticket) == (ticket.branch_id, 3, ticket)
    # An open turn is reported whichever branch is asked about: it blocks them all.
    there = direct.status(MAC, session_id=sid, branch_id='main')
    assert (there.branch_id, there.revision, there.ticket) == ('main', 6, ticket)
    _refused('not_found', lambda: direct.status(MAC, session_id=sid, branch_id='missing'))
    direct.cancel(ticket.turn_id)
    assert direct.status(MAC, request_id='edit').branch_id == ticket.branch_id


def test_a_sibling_is_unreadable(store, direct):
    sid = _talk(store, 'one', 'two', 'secret', 'four')
    branch = _edit(store, direct, sid, 3).branch_id
    read = read_conversation(store, sid, 4, 50, branch_id=branch)
    assert 'edited' in read and 'secret' not in read and 'four' not in read
    assert read_conversation(store, sid, 5, 1, branch_id=branch).endswith('has messages 1 to 4.')
    assert 'secret' in read_conversation(store, sid, 4, 50, branch_id='main')
    assert 'secret' not in read_conversation(store, sid, 4, 50)  # the active one
    turns = store.history(sid, branch_id='main')
    # A marker from another branch means nothing here, so everything counts as unseen.
    assert [t.text for t in store.turns_after(sid, turns[3].id, 100)] == ['one', 'two', 'edited', 'new reply']


def test_the_feed_holds_every_branch(store, direct):
    sid = _talk(store, 'one', 'two', 'three', 'four')
    branch = _edit(store, direct, sid, 3).branch_id

    def entries():
        with store.transaction() as conn:
            page = changes.page(conn, '', 0)
        return {e['id']: (e['revision'], e['state']['branch_id'], e['state']['revision']) for e in page.entries}

    expected = {f'{sid}/main': (4, 'main', 4), f'{sid}/{branch}': (4, branch, 4)}
    assert entries() == expected
    with store.transaction() as conn:  # an older server wrote these, or a restored copy lost them
        conn.execute('DELETE FROM changes')
        changes.open_feed(conn)
    assert entries() == expected


def test_history_names_the_alternatives(client):
    store = gateway.store
    direct = DirectTurns(store)
    sid = _talk(store, 'one', 'two', 'three', 'four')
    second = _edit(store, direct, sid, 3).branch_id
    third = _edit(store, direct, sid, 1, text='other start', branch=second, request='edit-2').branch_id
    fourth = _edit(store, direct, sid, 3, text='again', branch=second, request='edit-3').branch_id

    def shown(**params):
        rows = client.get('/history', params={'session_id': sid, **params}).json()
        return [(r['text'], r['branch_id'], r['alternatives']) for r in rows]

    starts, thirds = ['main', third], ['main', second, fourth]
    assert shown() == [('one', 'main', starts), ('two', 'main', []), ('again', fourth, thirds), ('new reply', fourth, [])]
    assert shown(branch_id='main') == [('one', 'main', starts), ('two', 'main', []), ('three', 'main', thirds), ('four', 'main', [])]
    assert shown(branch_id=third) == [('other start', third, starts), ('new reply', third, [])]
    assert client.get('/history', params={'session_id': sid, 'branch_id': 'missing'}).status_code == 404


def test_a_manual_fork_is_a_separate_conversation(store, direct):
    sid = _talk(store, 'one', 'two', 'three', 'four')
    store.set_conversation_provider(sid, 'codex')
    branch = _edit(store, direct, sid, 3).branch_id
    with store.transaction() as conn:
        conn.execute("UPDATE turns SET steps = ? WHERE text = 'two'", ('[{"kind": "compacted"}]',))
    path = store.history(sid, branch_id=branch)
    args = {'session_id': sid, 'branch_id': branch, 'turn_id': path[2].id}
    done = Commands(store).run(MAC, 'fork-1', 'fork_conversation', args)
    copy = done.result['session_id']
    assert Commands(store).run(MAC, 'fork-1', 'fork_conversation', args) == done
    copied = store.history(copy)
    assert [(t.role, t.text, t.ts, t.compute, t.branch_id) for t in copied] == [
        (t.role, t.text, t.ts, t.compute, 'main') for t in path[:3]]
    assert [t.steps for t in copied] == [(), ({'kind': 'compacted'},), ()]
    assert not {t.id for t in copied} & {t.id for t in path}
    assert store.native_ref(copy, 'claude') is None and store.conversation_provider(copy) == ('claude', None)
    store.add_turn(copy, 'bt', 'only here')
    assert _texts(store, sid) == ['one', 'two', 'edited', 'new reply']
    listed = {s['id']: s['label'] for s in store.list_sessions()}
    assert listed == {sid: 'one', copy: 'one (fork)'} and store.list_sessions()[0]['id'] == copy
    with store.transaction() as conn:
        assert f'{copy}/main' in {e['id'] for e in changes.page(conn, '', 0).entries}
    for wrong in ({'branch_id': 'main'}, {'turn_id': 'missing'}, {'session_id': 'missing'}):
        _refused('not_found', Commands(store).run, MAC, 'fork-2', 'fork_conversation', args | wrong)


def test_the_live_session_is_not_reused_on_another_branch(store, direct, monkeypatch):
    from bt.llm.provider import Conversation
    from bt.llm.sessions import SessionManager

    opened = []

    class Session:
        native_ref = None
        async def close(self):
            opened.append('closed')

    class Provider:
        async def open_session(self, conv, ref):
            opened.append(ref)
            return Session()

    sid = _talk(store, 'one', 'two')
    store.set_native_ref(sid, 'claude', 'main-ref', None)

    async def run():
        manager = SessionManager({'claude': Provider()})
        await manager.acquire(Conversation(sid, None), 'claude', store=store)
        await manager.acquire(Conversation(sid, None), 'claude', store=store)
        await asyncio.to_thread(_edit, store, direct, sid, 1)
        await manager.acquire(Conversation(sid, None), 'claude', store=store)

    asyncio.run(run())
    assert opened == ['main-ref', 'closed', None]


def test_an_open_turn_reads_its_own_branch(client):
    store = gateway.store
    sid = _talk(store, 'one', 'two', 'secret', 'four')
    ask = {'v': 2, 'type': 'read', 'at': 3, 'count': 50, 'text_offset': 0}
    with client.websocket_connect('/runtime/v1/ws') as ws:
        ws.send_json({'v': 2, 'type': 'hello', 'profile_id': MAC})
        ws.receive_json()
        ticket = _edit(store, DirectTurns(store), sid, 3, reply=None)

        def read(**changes):
            ws.send_json(ask | {'turn_id': ticket.turn_id} | changes)
            return ws.receive_json()

        answer = read()
        assert answer['type'] == 'read' and answer['turn_id'] == ticket.turn_id
        assert 'edited' in answer['text'] and 'secret' not in answer['text']
        assert read(at=4)['text'].endswith('has messages 1 to 3.')
        for wrong in ({'at': 0}, {'count': 51}, {'text_offset': -1}):
            assert read(**wrong)['code'] == 'invalid'
        assert read(turn_id='missing')['code'] == 'not_found'
        DirectTurns(store).cancel(ticket.turn_id)
        assert read()['code'] == 'conflict'  # only while the turn runs
        other = DirectTurns(store).begin(sid, 'o', 4, 'claude', 'x', 'other-mac', 'main')
        assert read(turn_id=other.turn_id)['code'] == 'conflict'
