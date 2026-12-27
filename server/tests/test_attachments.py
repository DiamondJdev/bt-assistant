import asyncio
import hashlib
import os
import time
import uuid

import pytest
from fastapi.testclient import TestClient

from bt.backup import backup_database, main as backup_main
from bt.gateway import gateway
from bt.transcript import attachments, branches
from bt.transcript.commands import Commands
from bt.transcript.direct import DirectError, DirectTurns, Fork
from bt.transcript.store import TranscriptStore

MAC = 'mac-dev'
PNG = b'\x89PNG\r\n\x1a\n' + b'pixels'


@pytest.fixture
def store(tmp_path, monkeypatch):
    db = TranscriptStore(str(tmp_path / 'bt.db'))
    monkeypatch.setattr('bt.transcript.store._STORE', db)
    monkeypatch.setattr(gateway, 'store', db)
    yield db
    db.close()


@pytest.fixture
def direct(store):
    return DirectTurns(store)


@pytest.fixture
def client(store):
    # Without the lifespan, which would close the store when it ends.
    return TestClient(gateway.app, base_url='https://testserver')


def put(client, data=b'hello', id=None, profile=MAC, name='notes.txt', **changed):
    headers = {
        'X-BT-Profile': profile, 'X-BT-Name': name, 'X-BT-Size': str(len(data)),
        'X-BT-SHA256': hashlib.sha256(data).hexdigest(), **changed,
    }
    id = id or str(uuid.uuid4())
    return id, client.put(f'/runtime/v1/attachments/{id}', content=data, headers=headers)


def uploaded(client, *args, **kwargs):
    id, answer = put(client, *args, **kwargs)
    assert answer.status_code == 200, answer.text
    return id


def begin(direct, ids, session='', request='req-1', revision=0, profile=MAC, **more):
    return direct.begin(session, request, revision, 'claude', 'Look', profile, attachment_ids=tuple(ids), **more)


def finish(direct, ticket):
    return direct.finish(ticket.turn_id, ticket.revision, 'completed', 'Seen', None)


def refused(store, direct, ids, **more):
    tables = ('sessions', 'turns', 'direct_turns', 'turn_attachments')
    count = lambda: [store._conn.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0] for t in tables]
    before = count()
    with pytest.raises(DirectError) as caught:
        begin(direct, ids, **more)
    assert count() == before
    return caught.value.code


def state(store, id):
    row = store._conn.execute('SELECT state FROM attachments WHERE id = ?', (id,)).fetchone()
    return row and row[0]


def files(store):
    return sorted(p.name for p in store.attachments.iterdir()) if store.attachments.exists() else []


# -- uploading --

def test_an_upload_is_ready_once_its_hash_matches(client, store):
    id, answer = put(client, PNG, name='red.png')
    assert answer.status_code == 200
    assert answer.json() == {
        'id': id, 'name': 'red.png', 'media_type': 'image/png', 'size': len(PNG),
        'sha256': hashlib.sha256(PNG).hexdigest(), 'state': 'ready', 'revision': 2,
    }
    assert files(store) == [hashlib.sha256(PNG).hexdigest()]
    assert store.attachments.stat().st_mode & 0o077 == 0


def test_a_repeated_upload_succeeds_and_a_different_one_conflicts(client, store):
    id = uploaded(client)
    assert put(client, id=id)[1].json()['revision'] == 2
    assert put(client, b'other', id=id)[1].status_code == 409
    assert put(client, id=id, profile='other-mac')[1].status_code == 409
    assert len(files(store)) == 1


@pytest.mark.parametrize('changed, status', [
    ({'X-BT-SHA256': '0' * 64}, 422),
    ({'X-BT-Size': '4'}, 413),
    ({'X-BT-Size': '9'}, 422),
])
def test_bytes_that_do_not_match_are_never_ready(client, store, direct, changed, status):
    id, answer = put(client, **changed)
    assert answer.status_code == status
    assert state(store, id) == 'uploading' and files(store) == []
    assert refused(store, direct, [id]) == 'attachment_missing'


def test_an_interrupted_upload_can_be_sent_again(store, direct, client):
    data = b'hello'
    declared = attachments.Declared(str(uuid.uuid4()), 'a.txt', 5, hashlib.sha256(data).hexdigest())

    async def cut():
        yield b'he'
        raise ConnectionError

    with pytest.raises(ConnectionError):
        asyncio.run(attachments.receive(store, MAC, declared, cut()))
    assert state(store, declared.id) == 'uploading' and files(store) == []
    assert refused(store, direct, [declared.id]) == 'attachment_missing'
    uploaded(client, data, id=declared.id, name='a.txt')
    assert begin(direct, [declared.id]).state == 'running'


def test_too_much_is_refused_while_it_arrives(store):
    declared = attachments.Declared(str(uuid.uuid4()), 'a.txt', 4, '0' * 64)
    read = 0

    async def endless():
        nonlocal read
        while True:
            read += 4
            yield b'aaaa'

    with pytest.raises(attachments.Refused) as caught:
        asyncio.run(attachments.receive(store, MAC, declared, endless()))
    assert caught.value.status == 413 and read == 8


@pytest.mark.parametrize('changed', [
    {'X-BT-Size': str(attachments.MAX_BYTES + 1)}, {'X-BT-Size': '0'}, {'X-BT-Size': '-5'}, {'X-BT-Size': 'x'},
    {'X-BT-SHA256': '../../etc/passwd'}, {'X-BT-SHA256': 'A' * 64}, {'X-BT-Name': ''}, {'X-BT-Name': '%0A%00'}, {'X-BT-Profile': ''},
])
def test_unusable_headers_are_refused(client, store, changed):
    assert put(client, **changed)[1].status_code in (413, 422)
    assert store._conn.execute('SELECT COUNT(*) FROM attachments').fetchone() == (0,)


@pytest.mark.parametrize('id', ['..%2F..%2Fbt.db', 'not-a-uuid', 'x' * 36])
def test_an_id_must_be_a_uuid(client, store, id):
    assert client.put(f'/runtime/v1/attachments/{id}', content=b'x').status_code in (404, 422)
    assert files(store) == []


@pytest.mark.parametrize('data, media_type', [
    (PNG, 'image/png'), (b'\xff\xd8\xff\xe0 jpeg', 'image/jpeg'), (b'GIF89a..', 'image/gif'),
    (b'RIFF\x00\x00\x00\x00WEBPVP8 ', 'image/webp'), ('héllo\n'.encode(), 'text/plain'), (b'<svg onload="x"/>', 'text/plain'),
    (b'\x00\x01\x02', None), (b'%PDF-1.7\n\xe2\xe3', None), (b'\xff\xfeh\x00', None), (b'esc \x1b[31m', None),
])
def test_the_type_comes_from_the_bytes(client, store, data, media_type):
    id, answer = put(client, data, name='claims-to-be.png')
    if media_type is None:
        assert answer.status_code == 415 and state(store, id) == 'uploading' and files(store) == []
    else:
        assert answer.json()['media_type'] == media_type


def test_names_are_only_labels(client, store):
    id = uploaded(client, name='..%2F..%2Fa%0Ab%E2%80%AF.txt')
    assert store._conn.execute('SELECT name FROM attachments WHERE id = ?', (id,)).fetchone() == ('../../a b .txt',)
    assert files(store) == [hashlib.sha256(b'hello').hexdigest()]


def test_other_sites_cannot_upload_or_read(client):
    id = uploaded(client)
    evil = {'origin': 'https://evil.example', 'X-BT-Profile': MAC}
    assert client.get(f'/runtime/v1/attachments/{id}', headers=evil).status_code == 403
    assert put(client, origin='https://evil.example')[1].status_code == 403


# -- claiming --

def test_begin_claims_and_history_shows_it(client, store, direct):
    ids = [uploaded(client, name='b.txt'), uploaded(client, PNG, name='a.png')]
    ticket = begin(direct, ids)
    assert begin(direct, ids) == ticket
    with pytest.raises(DirectError, match='already used'):
        begin(direct, ids[:1])
    assert ticket.history == ({'role': 'user', 'text': 'Look', 'attachments': ['b.txt', 'a.png']},)
    shown = client.get('/history', params={'session_id': ticket.session_id}).json()
    assert [a['id'] for a in shown[0]['attachments']] == ids
    assert set(shown[0]['attachments'][0]) == {'id', 'name', 'media_type', 'size', 'sha256'}


def test_a_failed_begin_claims_nothing(client, store, direct):
    good = uploaded(client)
    assert refused(store, direct, [good, str(uuid.uuid4())]) == 'attachment_missing'
    assert refused(store, direct, [good], revision=3) == 'conflict'
    assert refused(store, direct, [good], profile='other-mac') == 'attachment_missing'
    assert store._conn.execute('SELECT session_id FROM attachments').fetchall() == [(None,)]
    ticket = begin(direct, [good])
    assert refused(store, direct, [good], request='req-2') == 'attachment_missing'  # another conversation's now
    assert ticket.turn_id


def test_every_branch_of_the_conversation_can_use_it(client, store, direct):
    id = uploaded(client)
    first = begin(direct, [id])
    finish(direct, first)
    second = direct.begin(first.session_id, 'req-2', 2, 'claude', 'More', MAC)
    finish(direct, second)
    again = begin(direct, [id], session=first.session_id, request='req-3', revision=0, fork=Fork(None))
    finish(direct, again)
    later = direct.begin(first.session_id, 'req-4', 2, 'claude', 'Other', MAC, 'main', Fork(first_reply(store, first)))
    for branch in ('main', again.branch_id, later.branch_id):
        assert [a['id'] for a in store.history(first.session_id, branch_id=branch)[0].attachments] == [id]
    # What a job delegated from a turn may read.
    with store.transaction() as conn:
        on = lambda ticket: [a['id'] for a in attachments.on_path(conn, ticket.session_id, ticket.branch_id, ticket.turn_id)]
        assert on(later) == on(again) == [id]
        assert attachments.on_path(conn, first.session_id, 'main', again.turn_id) == ()


def first_reply(store, ticket):
    return store.history(ticket.session_id, branch_id='main')[1].id


def test_a_path_stops_at_the_turn(client, store, direct):
    one, two = uploaded(client), uploaded(client, b'two')
    first = begin(direct, [one])
    finish(direct, first)
    second = begin(direct, [two], session=first.session_id, request='req-2', revision=2)
    with store.transaction() as conn:
        assert [a['id'] for a in attachments.on_path(conn, first.session_id, 'main', first.turn_id)] == [one]
        assert [a['id'] for a in attachments.on_path(conn, first.session_id, 'main', second.turn_id)] == [one, two]


def test_a_fork_keeps_the_file_after_the_source_is_deleted(client, store, direct):
    id = uploaded(client)
    ticket = begin(direct, [id])
    finish(direct, ticket)
    copy = Commands(store).run(MAC, 'c-1', 'fork_conversation', {
        'session_id': ticket.session_id, 'branch_id': 'main', 'turn_id': ticket.turn_id,
    }).result['session_id']
    [copied] = store.history(copy)[0].attachments
    assert copied['id'] != id and copied['name'] == 'notes.txt'

    def delete(session):
        with store.transaction() as conn:
            conn.execute('DELETE FROM turn_attachments WHERE turn_id IN (SELECT id FROM turns WHERE session_id = ?)', (session,))
            conn.execute('DELETE FROM attachments WHERE session_id = ?', (session,))
        attachments.sweep(store)

    delete(ticket.session_id)
    assert client.get(f"/runtime/v1/attachments/{copied['id']}").content == b'hello'
    delete(copy)
    assert files(store) == []


# -- reading and expiry --

def test_an_upload_is_private_until_it_is_sent(client, direct):
    id = uploaded(client, b'<script>', name='x.html')
    path = f'/runtime/v1/attachments/{id}'
    assert client.get(path).status_code == client.get(path, headers={'X-BT-Profile': 'other'}).status_code == 404
    assert client.get(path, headers={'X-BT-Profile': MAC}).content == b'<script>'
    begin(direct, [id])
    answer = client.get(path)
    assert answer.content == b'<script>' and answer.headers['content-type'].startswith('text/plain')
    assert answer.headers['x-content-type-options'] == 'nosniff' and answer.headers['content-disposition'] == 'attachment'


def test_unclaimed_uploads_go_after_seven_days(client, store, direct):
    old, kept, sent = uploaded(client, b'old'), uploaded(client, b'kept'), uploaded(client, b'sent')
    begin(direct, [sent])
    (store.attachments / 'upload-1.part').write_bytes(b'left by a crash')
    os.utime(store.attachments / 'upload-1.part', (0, 0))
    with store.transaction() as conn:
        conn.execute('UPDATE attachments SET created_at = ? WHERE id != ?', (time.time() - 7 * 86400 - 1, kept))
    attachments.sweep(store)
    assert state(store, old) is None and state(store, kept) == state(store, sent) == 'ready'
    assert files(store) == sorted(hashlib.sha256(d).hexdigest() for d in (b'kept', b'sent'))
    assert refused(store, direct, [old], request='req-2') == 'attachment_missing'
    uploaded(client, b'old', id=old)
    assert begin(direct, [old], request='req-2').state == 'running'


# -- backups --

def test_a_backup_brings_back_the_files(client, store, direct, tmp_path):
    ticket = begin(direct, [uploaded(client), uploaded(client, PNG, name='a.png')])
    backup_database(tmp_path / 'bt.db', tmp_path / 'backups/bt-1.sqlite3')
    for file in store.attachments.iterdir():
        file.unlink()
    restored = TranscriptStore(str(tmp_path / 'backups/bt-1.sqlite3'))
    [turn] = restored.history(ticket.session_id)
    assert [attachments.path(restored, a).read_bytes() for a in turn.attachments] == [b'hello', PNG]
    assert (tmp_path / 'backups/attachments').stat().st_mode & 0o077 == 0
    restored.close()


@pytest.mark.parametrize('lost', [True, False])
def test_a_bad_file_fails_the_job_but_keeps_the_conversations(client, store, direct, tmp_path, monkeypatch, lost):
    backups = tmp_path / 'backups'
    monkeypatch.setattr('sys.argv', ['bt.backup', str(tmp_path / 'bt.db'), str(backups)])
    ticket = begin(direct, [uploaded(client), uploaded(client, PNG, name='a.png')])
    bad = store.attachments / hashlib.sha256(b'hello').hexdigest()
    bad.unlink() if lost else bad.write_bytes(b'damaged')
    for _ in range(9):
        with pytest.raises(RuntimeError, match='1 attachment'):
            backup_main()
    kept = sorted(backups.glob('bt-*.sqlite3'))
    assert len(kept) == 7 and not list(backups.glob('*.tmp'))
    assert [p.name for p in (backups / 'attachments').iterdir()] == [hashlib.sha256(PNG).hexdigest()]
    restored = TranscriptStore(str(kept[-1]))
    assert len(restored.history(ticket.session_id)) == 1
    restored.close()


def test_old_backups_take_their_files_with_them(client, store, tmp_path, monkeypatch):
    backups = tmp_path / 'backups'
    monkeypatch.setattr('sys.argv', ['bt.backup', str(tmp_path / 'bt.db'), str(backups)])
    uploaded(client, b'gone')
    backup_main()
    with store.transaction() as conn:
        conn.execute('DELETE FROM attachments')
    uploaded(client, b'kept')
    for _ in range(7):
        backup_main()
    assert len(list(backups.glob('bt-*.sqlite3'))) == 7
    assert [p.name for p in (backups / 'attachments').iterdir()] == [hashlib.sha256(b'kept').hexdigest()]


def test_an_old_database_opens_without_attachments(tmp_path):
    path = tmp_path / 'old.db'
    db = TranscriptStore(str(path))
    sid = db.new_session()
    db.add_turn(sid, 'user', 'Hi')
    with db.transaction() as conn:
        conn.execute('DROP TABLE turn_attachments')
        conn.execute('DROP TABLE attachments')
    db.close()
    backup_database(path, tmp_path / 'backups/bt-1.sqlite3')
    db = TranscriptStore(str(path))
    assert db.history(sid)[0].attachments == ()
    with db.transaction() as conn:
        assert branches.revision(conn, sid, 'main') == 1
    db.close()


def test_status_gives_a_profile_its_own_sessions_only(client, store, direct):
    ticket = begin(direct, [])
    direct.finish(ticket.turn_id, ticket.revision, 'completed', 'Seen', 'native-1')
    assert direct.status(MAC, session_id=ticket.session_id).resume_refs == {'claude': 'native-1'}
    assert direct.status('other-mac', session_id=ticket.session_id).resume_refs == {}


def test_the_sweep_goes_on_past_an_upload_that_just_finished(client, store):
    uploaded(client)
    (store.attachments / 'unused').write_bytes(b'x')
    (store.attachments / 'upload-2.part').symlink_to('nowhere')  # listed, and gone by the time it's looked at
    attachments.sweep(store)
    assert not (store.attachments / 'unused').exists()


def test_reading_a_conversation_asks_for_its_files_once(client, store, direct):
    session = ''
    for n in range(3):
        ticket = begin(direct, [uploaded(client, b'%d' % n), uploaded(client, b'%d!' % n)], session=session, request=f'r{n}', revision=2 * n)
        session = ticket.session_id
        finish(direct, ticket)
    asked = []
    store._conn.set_trace_callback(lambda sql: asked.append(sql) if 'turn_attachments' in sql else None)
    turns = store.history(session)
    assert len(asked) == 1
    assert [[a['size'] for a in t.attachments] for t in turns if t.role == 'user'] == [[1, 2]] * 3
    asked.clear()
    ticket = begin(direct, [], session=session, request='last', revision=6)
    assert len(asked) == 1 and [len(m.get('attachments', ())) for m in ticket.history] == [2, 0, 2, 0, 2, 0, 0]
