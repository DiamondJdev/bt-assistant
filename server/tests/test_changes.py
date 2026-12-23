import sqlite3

import pytest

from bt.backup import backup_database
from bt.transcript import changes
from bt.transcript.direct import DirectTurns
from bt.transcript.store import RequestRow, TranscriptStore


@pytest.fixture
def store(tmp_path):
	db = TranscriptStore(str(tmp_path / 'bt.db'))
	yield db
	db.close()


def _read(store, epoch='', after=0, **kwargs):
	with store.transaction() as conn:
		return changes.page(conn, epoch, after, **kwargs)


def _request(rid='q1'):
	return RequestRow(rid, None, 'mcp', 'tool', 'Do it', 'pending', None, 1.0, '{"secret": 1}')


def test_each_object_has_one_entry_holding_its_latest_state(store):
	sid = store.new_session()
	first = _read(store)
	assert [(e['kind'], e['id'], e['revision']) for e in first.entries] == [('branch', f'{sid}/main', 0)]
	store.add_turn(sid, 'user', 'one')
	store.add_turn(sid, 'bt', 'two')
	after = _read(store, first.epoch, first.seq)
	assert not after.reset
	assert after.entries == ({
		'kind': 'branch', 'id': f'{sid}/main', 'revision': 2, 'deleted': False,
		'state': {'session_id': sid, 'branch_id': 'main', 'revision': 2},
	},)
	assert after.seq > first.seq
	assert _read(store, after.epoch, after.seq).entries == ()


def test_direct_turns_move_the_branch(store):
	direct = DirectTurns(store)
	ticket = direct.begin('', 'r1', 0, 'claude', 'hi', 'mac')
	began = _read(store)
	assert [e['revision'] for e in began.entries] == [1]
	direct.finish(ticket.turn_id, 1, 'completed', 'reply', None)
	assert [e['revision'] for e in _read(store, began.epoch, began.seq).entries] == [2]


def test_requests_settle_without_sharing_their_arguments(store):
	store.add_request(_request())
	pending = _read(store)
	assert (pending.entries[0]['revision'], pending.entries[0]['state']['status']) == (1, 'pending')
	assert 'arguments' not in pending.entries[0]['state']
	store.settle_request('q1', 'resolved', 'accept')
	settled = _read(store, pending.epoch, pending.seq).entries
	assert [(e['revision'], e['state']['decision']) for e in settled] == [(2, 'accept')]


def test_requests_expired_at_startup_are_reported(store):
	store.add_request(RequestRow('q1', None, 'claude', 'tool', 'Do it', 'pending', None, 1.0))
	seen = _read(store)
	assert store.expire_pending() == 1
	assert [e['state']['status'] for e in _read(store, seen.epoch, seen.seq).entries] == ['expired']


def test_pages_are_bounded_and_continue(store):
	ids = [store.new_session() for _ in range(5)]
	epoch, after, seen, more = '', 0, [], True
	while more:
		page = _read(store, epoch, after, limit=2)
		assert len(page.entries) <= 2
		seen += [e['state']['session_id'] for e in page.entries]
		epoch, after, more = page.epoch, page.seq, page.more
	assert seen == ids


@pytest.mark.parametrize('wrong', ['epoch', 'ahead'])
def test_a_cursor_from_another_history_starts_over(store, wrong):
	store.new_session()
	head = _read(store)
	page = _read(store, 'other', head.seq) if wrong == 'epoch' else _read(store, head.epoch, head.seq + 1)
	assert page.reset
	assert len(page.entries) == 1


def test_a_deleted_object_stays_as_a_marker(store):
	with store.transaction() as conn:
		changes.record(conn, 'request', 'gone', 3, deleted=True)
	assert _read(store).entries == ({'kind': 'request', 'id': 'gone', 'revision': 3, 'deleted': True, 'state': None},)


# A rolled-back server meets kinds that only a newer one knows.
def test_a_kind_this_server_does_not_know_is_passed_over(store):
	with store.transaction() as conn:
		changes.record(conn, 'from-the-future', 'x', 1)
	sid = store.new_session()
	page = _read(store)
	assert [e['id'] for e in page.entries] == [f'{sid}/main']
	assert _read(store, page.epoch, page.seq).entries == ()


def test_a_rolled_back_write_leaves_no_change(store):
	sid = store.new_session()
	head = _read(store)
	store._conn.execute("CREATE TRIGGER stop AFTER INSERT ON turns BEGIN SELECT RAISE(ABORT, 'disk'); END")
	with pytest.raises(sqlite3.Error):
		store.add_turn(sid, 'user', 'lost')
	assert _read(store, head.epoch, head.seq).entries == ()


# An older server, or one from before the feed, writes turns and requests without recording them.
def test_opening_catches_up_with_writes_the_feed_missed(tmp_path):
	path = str(tmp_path / 'bt.db')
	store = TranscriptStore(path)
	sid = store.new_session()
	store.add_request(_request())
	head = _read(store)
	store._conn.execute("INSERT INTO turns (id, session_id, ts, role, text) VALUES ('t', ?, 1, 'user', 'x')", (sid,))
	store._conn.execute("UPDATE requests SET status = 'resolved'")
	store._conn.execute("INSERT INTO sessions (id, started_at) VALUES ('new', 2)")
	store._conn.commit()
	store.close()
	store = TranscriptStore(path)
	missed = _read(store, head.epoch, head.seq)
	assert not missed.reset
	assert {(e['id'], e['revision']) for e in missed.entries} == {(f'{sid}/main', 1), ('q1', 2), ('new/main', 0)}
	store.close()
	store = TranscriptStore(path)
	assert _read(store, missed.epoch, missed.seq).entries == ()
	store.close()


def test_every_restore_of_a_backup_starts_a_new_epoch(tmp_path):
	store = TranscriptStore(str(tmp_path / 'live.db'))
	store.new_session()
	epochs = {_read(store).epoch}
	backup_database(tmp_path / 'live.db', tmp_path / 'copy.db')
	for name in ('one.db', 'two.db'):
		(tmp_path / name).write_bytes((tmp_path / 'copy.db').read_bytes())
		restored = TranscriptStore(str(tmp_path / name))
		epochs.add(_read(restored).epoch)
		restored.close()
	assert len(epochs) == 3
	assert _read(store).epoch in epochs
	store.close()


def test_listeners_hear_about_commits_only(store):
	heard = []
	stop = store.listen(lambda: heard.append(1))
	sid = store.new_session()
	assert len(heard) == 1
	store.set_conversation_provider(sid, 'codex')  # not in the feed
	assert len(heard) == 1
	stop()
	store.new_session()
	assert len(heard) == 1
