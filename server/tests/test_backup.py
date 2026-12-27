import os
import sqlite3
import sys
import time

import pytest

from bt.backup import backup_database, main
from bt.transcript.store import TranscriptStore


def test_backup_captures_live_wal_and_can_be_restored(tmp_path):
    source = tmp_path / 'live.sqlite3'
    destination = tmp_path / 'backup.sqlite3'
    store = TranscriptStore(str(source))
    sid = store.new_session()
    store.add_turn(sid, 'user', 'Keep me')
    backup_database(source, destination)
    restored = TranscriptStore(str(destination))
    assert restored.history(sid)[0].text == 'Keep me'
    assert destination.stat().st_mode & 0o077 == 0
    restored.close()
    store.close()


def test_backup_does_not_replace_existing_files_or_create_missing_source(tmp_path):
    missing = tmp_path / 'missing.sqlite3'
    destination = tmp_path / 'existing.sqlite3'
    destination.write_bytes(b'preserve this')
    with pytest.raises((FileExistsError, sqlite3.OperationalError)):
        backup_database(missing, destination)
    assert destination.read_bytes() == b'preserve this'
    assert not missing.exists()


def test_main_keeps_the_seven_newest_copies(tmp_path, monkeypatch):
    source = tmp_path / 'live.sqlite3'
    TranscriptStore(str(source)).close()
    backups = tmp_path / 'backups'
    backups.mkdir()
    for day in range(1, 10):
        (backups / f'bt-2026120{day}T000000000000.sqlite3').write_bytes(b'old')
    monkeypatch.setattr(sys, 'argv', ['bt.backup', str(source), str(backups)])
    main()
    kept = sorted(p.name for p in backups.glob('bt-*.sqlite3'))
    assert len(kept) == 7
    assert 'bt-20261201T000000000000.sqlite3' not in kept
    assert 'bt-20261203T000000000000.sqlite3' not in kept


def test_main_removes_what_a_killed_backup_left(tmp_path, monkeypatch):
    source = tmp_path / 'live.sqlite3'
    TranscriptStore(str(source)).close()
    backups = tmp_path / 'backups'
    backups.mkdir()
    left, running = backups / 'tmpold.sqlite3.tmp', backups / 'tmpnew.sqlite3.tmp'
    left.write_bytes(b'half')
    running.write_bytes(b'half')
    os.utime(left, (time.time() - 90_000,) * 2)
    monkeypatch.setattr(sys, 'argv', ['bt.backup', str(source), str(backups)])
    main()
    assert not left.exists() and running.exists()  # one started by hand may still be going
