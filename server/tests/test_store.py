import sqlite3

import pytest

from bt.transcript.store import TranscriptStore


@pytest.fixture
def store():
    db = TranscriptStore(':memory:')
    yield db
    db.close()


def test_model_gets_newest_messages_in_order(store):
    sid = store.new_session()
    for i in range(55):
        store.add_turn(sid, 'user', f'message {i}')
    messages = store.as_chat_messages(sid)
    assert len(messages) == 50
    assert messages[0]['content'] == 'message 5'
    assert messages[-1]['content'] == 'message 54'


def test_unknown_session_cannot_receive_or_return_turns(store):
    with pytest.raises(KeyError):
        store.history('missing')
    with pytest.raises(KeyError):
        with store.conversation('missing'):
            pass
    with pytest.raises(sqlite3.IntegrityError):
        store.add_turn('missing', 'user', 'orphan')


def test_conversation_lease_rejects_overlap_and_releases_on_error(store):
    sid = store.new_session()
    with pytest.raises(RuntimeError, match='provider failed'):
        with store.conversation(sid):
            with pytest.raises(RuntimeError, match='busy'):
                with store.conversation(sid):
                    pass
            raise RuntimeError('provider failed')
    with store.conversation(sid):
        store.add_turn(sid, 'user', 'retry')
    assert store.history(sid)[0].text == 'retry'


def test_sessions_survive_reopening_database(tmp_path):
    path = str(tmp_path / 'bt.sqlite3')
    store = TranscriptStore(path)
    sid = store.new_session()
    store.add_turn(sid, 'user', 'Remember this')
    store.close()
    store = TranscriptStore(path)
    assert store.list_sessions()[0]['id'] == sid
    assert store.list_sessions()[0]['label'] == 'Remember this'
    store.close()


def test_user_turn_keeps_context(tmp_path):
    store = TranscriptStore(str(tmp_path / 'bt.db'))
    sid = store.new_session()
    store.add_turn(sid, 'user', 'Hi', input_mode='text', context='Pomodoro idle')
    assert store.history(sid)[0].context == 'Pomodoro idle'
    assert 'Pomodoro idle' not in store.as_chat_messages(sid)[0]['content']
    store.close()


def test_existing_database_gains_context_column(tmp_path):
    path = str(tmp_path / 'bt.db')
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE sessions (id TEXT PRIMARY KEY, started_at REAL NOT NULL, label TEXT);
        CREATE TABLE turns (
            id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id), ts REAL NOT NULL,
            role TEXT NOT NULL, text TEXT NOT NULL, input_mode TEXT, compute TEXT
        );
        INSERT INTO sessions VALUES ('s1', 0, NULL);
        INSERT INTO turns VALUES ('t1', 's1', 1, 'user', 'Old', 'text', NULL);
    """)
    conn.commit()
    conn.close()
    store = TranscriptStore(path)
    assert store.history('s1')[0].context is None
    store.add_turn('s1', 'user', 'Next', context='x')
    assert store.history('s1')[-1].context == 'x'
    store.close()
    store = TranscriptStore(path)  # reopening an upgraded database is a no-op
    assert store.history('s1')[-1].context == 'x'
    store.close()


def test_native_refs_round_trip_per_provider(store):
    sid = store.new_session()
    assert store.native_ref(sid, 'claude') is None
    store.set_native_ref(sid, 'claude', 'abc')
    store.set_native_ref(sid, 'ollama', 'xyz')
    store.set_native_ref(sid, 'claude', 'def')
    assert store.native_ref(sid, 'claude') == 'def'
    assert store.native_ref(sid, 'ollama') == 'xyz'
    store.set_native_ref(sid, 'claude', None)
    assert store.native_ref(sid, 'claude') is None
    assert store.native_ref(sid, 'ollama') == 'xyz'


def test_requests_settle_once_and_only_live_waits_expire(store):
    from bt.transcript.store import RequestRow

    sid = store.new_session()
    live = RequestRow('r1', sid, 'claude', 'Bash', 's', 'pending', None, 1.0)
    queued = RequestRow('r2', None, 'mcp', 'memory_write', 's', 'pending', None, 2.0, '{"name": "a"}')
    store.add_request(live)
    store.add_request(queued)
    assert [r.id for r in store.pending_requests()] == ['r1', 'r2']
    assert store.settle_request('r1', 'resolved', 'accept').decision == 'accept'
    assert store.settle_request('r1', 'cancelled', 'cancel') is None
    store.add_request(RequestRow('r3', sid, 'claude', 'Bash', 's', 'pending', None, 3.0))
    assert store.expire_pending() == 1
    assert store.get_request('r3').status == 'expired'
    assert [r.id for r in store.pending_requests()] == ['r2']
