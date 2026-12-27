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


def test_cut_off_notice_is_kept_for_the_user_but_not_the_model(store):
    from bt.llm.streaming import CUT_OFF_NOTICE
    sid = store.new_session()
    store.add_turn(sid, 'bt', '1. Eggs' + CUT_OFF_NOTICE)
    assert store.history(sid)[0].text == '1. Eggs' + CUT_OFF_NOTICE
    assert store.as_chat_messages(sid)[0]['content'] == '1. Eggs'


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
    assert (store.history('s1')[0].context, store.history('s1')[0].steps) == (None, ())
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


# ---- phase 5: conversation provider and last-seen markers ----

def test_conversation_provider_round_trips(store):
    sid = store.new_session()
    assert store.conversation_provider(sid) == (None, None)
    store.set_conversation_provider(sid, 'codex', 'claude')
    assert store.conversation_provider(sid) == ('codex', 'claude')
    entry = store.list_sessions()[0]
    assert entry['provider'] == 'codex'
    assert entry['fallback_from'] == 'claude'


def test_marker_is_saved_with_the_ref_and_dropped_with_it(store):
    sid = store.new_session()
    t = store.add_turn(sid, 'user', 'hi')
    store.set_native_ref(sid, 'claude', 'r1', seen_turn_id=t.id)
    assert store.seen_turn(sid, 'claude') == t.id
    assert store.native_ref(sid, 'claude') == 'r1'
    store.set_native_ref(sid, 'claude', None)
    assert store.seen_turn(sid, 'claude') is None


def test_turns_after_uses_insert_order_for_equal_timestamps(store, monkeypatch):
    import bt.transcript.store as store_mod
    monkeypatch.setattr(store_mod.time, 'time', lambda: 1000.0)
    sid = store.new_session()
    first = store.add_turn(sid, 'user', 'a')
    store.add_turn(sid, 'bt', 'b')
    store.add_turn(sid, 'user', 'c')
    assert [t.text for t in store.turns_after(sid, first.id, 10)] == ['b', 'c']


def test_turns_after_none_returns_the_newest_limit(store):
    sid = store.new_session()
    for i in range(5):
        store.add_turn(sid, 'user', str(i))
    assert [t.text for t in store.turns_after(sid, None, 2)] == ['3', '4']
    assert [t.text for t in store.turns_after(sid, 'not-a-turn', 10)] == ['0', '1', '2', '3', '4']


def test_turns_upto_reads_by_position_from_the_start(store):
    sid = store.new_session()
    turns = [store.add_turn(sid, 'user', str(i)) for i in range(10)]
    assert [t.text for t in store.turns_upto(sid, at=7, count=4)] == ['3', '4', '5', '6']
    assert [t.text for t in store.turns_upto(sid, at=2, count=50)] == ['0', '1']
    assert store.turn_count(sid) == 10
    assert store.turn_position(sid, turns[6].id) == 7
    assert store.turn_position(sid, 'not-a-turn') is None


OLD_SCHEMA = """
CREATE TABLE sessions (id TEXT PRIMARY KEY, started_at REAL NOT NULL, label TEXT);
CREATE TABLE turns (id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id), ts REAL NOT NULL,
	role TEXT NOT NULL, text TEXT NOT NULL, input_mode TEXT, compute TEXT, context TEXT);
CREATE TABLE provider_refs (session_id TEXT NOT NULL REFERENCES sessions(id), provider TEXT NOT NULL,
	native_ref TEXT NOT NULL, updated_at REAL NOT NULL, PRIMARY KEY (session_id, provider));
"""


def test_old_database_gains_columns_and_markers(tmp_path):
    path = str(tmp_path / 'old.db')
    conn = sqlite3.connect(path)
    conn.executescript(OLD_SCHEMA)
    conn.execute("INSERT INTO sessions VALUES ('s', 0, NULL)")
    rows = [('u1', 1, 'user', None), ('b1', 2, 'bt', 'claude'), ('u2', 3, 'user', None), ('b2', 4, 'bt', 'codex')]
    for tid, ts, role, compute in rows:
        conn.execute("INSERT INTO turns (id, session_id, ts, role, text, compute) VALUES (?, 's', ?, ?, 'x', ?)",
                     (tid, ts, role, compute))
    conn.execute("INSERT INTO provider_refs VALUES ('s', 'claude', 'r', 0)")
    conn.commit()
    conn.close()
    db = TranscriptStore(path)
    try:
        assert db.seen_turn('s', 'claude') == 'b1'
        assert db.conversation_provider('s') == (None, None)
    finally:
        db.close()


def _scans(conn, sql):
    return [row[3] for row in conn.execute(f'EXPLAIN QUERY PLAN {sql}', ('x',) * sql.count('?')) if row[3].startswith('SCAN')]


def _rows_without_an_index(conn):
    """Each column that SQLite would read a whole table for, once per message, file or action it deletes."""
    tables = [name for name, in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()]
    keys = [(t, key[3], key[2]) for t in tables for key in conn.execute(f"PRAGMA foreign_key_list({t})").fetchall()]
    return [(t, column) for t, column, parent in keys if parent in ('turns', 'attachments', 'actions')
            and _scans(conn, f'SELECT 1 FROM {t} WHERE {column} = ?')]


def test_deleting_and_a_jobs_actions_never_read_whole_tables(store):
    assert _rows_without_an_index(store._conn) == []
    assert _scans(store._conn, 'SELECT id, state FROM actions WHERE job_id = ?') == []


def test_a_database_from_before_the_indexes_gets_them_and_keeps_its_rows(tmp_path):
    path = str(tmp_path / 'old.db')
    db = TranscriptStore(path)
    sid = db.new_session()
    db.add_turn(sid, 'user', 'Keep me')
    db.close()
    conn = sqlite3.connect(path)
    for name, in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL").fetchall():
        conn.execute(f'DROP INDEX {name}')
    conn.execute('ALTER TABLE actions DROP COLUMN job_id')  # as it was before jobs
    conn.commit()
    conn.close()
    for _ in range(2):  # opening an upgraded one again changes nothing
        db = TranscriptStore(path)
        assert _rows_without_an_index(db._conn) == [] and _scans(db._conn, 'SELECT 1 FROM actions WHERE job_id = ?') == []
        assert [t.text for t in db.history(sid)] == ['Keep me']
        db.close()
