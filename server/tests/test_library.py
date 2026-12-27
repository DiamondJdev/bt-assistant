import pytest

from bt.library import MemoryStore


def test_store_on_missing_dir_reads_empty(tmp_path):
    store = MemoryStore(tmp_path / 'not-yet')
    assert store.index_lines() == []
    assert not (tmp_path / 'not-yet').exists()
    store.write('pilot', 'The Pilot is Jordan.', 'Callsign Jordan.')
    assert store.index_lines() == ['pilot: The Pilot is Jordan.']


def test_names_cannot_escape_the_memory_dir(tmp_path):
    store = MemoryStore(tmp_path / 'memory')
    memory = store.write('../../etc/passwd', 'Escape attempt.', 'body')
    assert memory.name == 'etc-passwd'
    assert (tmp_path / 'memory' / 'etc-passwd.md').is_file()
    with pytest.raises(ValueError):
        store.write('../..', 'No usable name.', 'body')


def test_index_sees_external_edits(tmp_path):
    store = MemoryStore(tmp_path)
    store.write('pilot', 'Old fact.', 'body')
    assert store.index_lines() == ['pilot: Old fact.']
    (tmp_path / 'extra.md').write_text('---\ndescription: Added by hand.\n---\n\nbody\n')
    assert 'extra: Added by hand.' in store.index_lines()


def test_index_is_not_reparsed_when_nothing_changed(tmp_path, monkeypatch):
    store = MemoryStore(tmp_path)
    store.write('pilot', 'Fact.', 'body')
    store.index_lines()
    loads = []
    monkeypatch.setattr(store, '_load', lambda path: loads.append(path))
    store.index_lines()
    assert loads == []


def test_search_ignores_filler_words(tmp_path):
    # Memories are searched with every voice turn, so small talk must not pull them into the prompt.
    store = MemoryStore(tmp_path)
    store.write('pilot', 'The Pilot is Jordan.', 'You are talking to Jordan, who does not like long answers.')
    assert store.search('how are you doing') == []
    assert [m.name for m in store.search('who is jordan')] == ['pilot']


def test_a_memory_named_by_hand_can_be_read_by_the_name_search_gives(tmp_path):
    store = MemoryStore(tmp_path)
    (tmp_path / 'My Note.md').write_text('---\ndescription: Kiln settings.\n---\n\nbody\n')
    (tmp_path / 'other.md').write_text('---\nname: Glaze Recipe\ndescription: Celadon.\n---\n\nbody\n')
    for query in ('kiln', 'celadon'):
        [found] = store.search(query)
        assert store.read(found.name) == found
    store.write('glaze', 'Slug.', 'body')
    assert store.read('Glaze').description == 'Slug.' and store.read('nothing') is None


def test_the_index_file_links_to_files_that_exist(tmp_path):
    store = MemoryStore(tmp_path)
    (tmp_path / 'other.md').write_text('---\nname: Glaze Recipe\ndescription: Celadon.\n---\n\nbody\n')
    (tmp_path / 'My Note.md').write_text('---\ndescription: Kiln settings.\n---\n\nbody\n')
    store.write_index()
    index = (tmp_path / 'MEMORY.md').read_text()
    assert '[Glaze Recipe](other.md)' in index and '[My Note](My%20Note.md)' in index


def test_an_index_that_could_not_be_written_keeps_its_old_text(tmp_path, monkeypatch):
    store = MemoryStore(tmp_path)
    store.write('pilot', 'Fact.', 'body')
    before = (tmp_path / 'MEMORY.md').read_text()
    (tmp_path / 'extra.md').write_text('---\ndescription: Added by hand.\n---\n\nbody\n')

    def full(*args):
        raise OSError('no space left')
    monkeypatch.setattr('bt.library.os.fsync', full)
    with pytest.raises(OSError):
        store.write_index()
    assert (tmp_path / 'MEMORY.md').read_text() == before
