import pytest
from fastapi.testclient import TestClient

from bt.gateway import chat_ws, gateway
from bt.transcript import actions
from bt.transcript.actions import Proposal
from bt.transcript.direct import DirectTurns, Fork
from bt.transcript.store import TranscriptStore


@pytest.fixture
def store(monkeypatch):
    db = TranscriptStore(':memory:')
    monkeypatch.setattr(gateway, 'store', db)
    monkeypatch.setattr(chat_ws, 'store', db)
    monkeypatch.setattr('bt.transcript.store._STORE', db)
    return db


@pytest.fixture
def client(store):
    with TestClient(gateway.app, base_url='https://testserver') as c:
        yield c


def _talk(store, *texts, label=None):
    sid = store.new_session(label)
    for i, text in enumerate(texts):
        store.add_turn(sid, 'bt' if i % 2 else 'user', text)
    return sid


def _found(client, query, **params):
    return client.get('/sessions', params={'q': query, **params}).json()


def test_search_finds_words_in_any_message(client, store):
    old = _talk(store, 'Hello', 'Hi there', 'Where is the zebra crossing?', 'By the lab', 'Thanks', 'Any time')
    _talk(store, 'Something else', 'Yes')
    [found] = _found(client, 'ZEBRA')
    turns = store.history(old)
    assert found['id'] == old and found['label'] == 'Hello'
    assert found['match'] == {'turn_id': turns[2].id, 'text': 'Where is the zebra crossing?', 'from_end': 4}


def test_a_title_match_needs_no_message(client, store):
    named = _talk(store, 'Hello', label='Zebra trip')
    [found] = _found(client, ' zebra ')
    assert found['id'] == named and found['match'] is None


def test_the_newest_matching_message_wins(client, store):
    sid = _talk(store, 'zebra one', 'ok', 'zebra two', 'ok')
    [found] = _found(client, 'zebra')
    assert found['match']['turn_id'] == store.history(sid)[2].id


@pytest.mark.parametrize('query, text', [('50%', 'At 50% now'), ('a_b', 'Rename a_b'), ('c\\d', 'Open c\\d')])
def test_wildcards_are_ordinary_characters(client, store, query, text):
    sid = _talk(store, text)
    _talk(store, 'At 500 now, rename axb, open cxd')
    assert [f['id'] for f in _found(client, query)] == [sid]


@pytest.mark.parametrize('query, text', [('résumé', 'MY RÉSUMÉ'), ('ÜBER', 'über uns'), ('strasse', 'Die Straße'), ('МОСКВА', 'москва')])
def test_case_never_matters(client, store, query, text):
    said = _talk(store, 'Hello', f'{"before " * 40}{text}')
    named = _talk(store, 'Hello', label=text)
    found = _found(client, query)
    assert [f['id'] for f in found] == [named, said]
    assert text in found[1]['match']['text']


def test_only_the_active_branch_is_searched(client, store):
    sid = _talk(store, 'one', 'two', 'zebra', 'four')
    direct = DirectTurns(store)
    ticket = direct.begin(sid, 'edit', 2, 'claude', 'giraffe', 'mac-dev', 'main', Fork(store.history(sid)[1].id))
    direct.finish(ticket.turn_id, ticket.revision, 'completed', 'new reply', None)
    assert _found(client, 'zebra') == []
    assert [f['id'] for f in _found(client, 'giraffe')] == [sid] == [f['id'] for f in _found(client, 'two')]


def test_a_match_on_another_branch_does_not_use_up_the_limit(client, store):
    shown = _talk(store, 'zebra')
    hidden = _talk(store, 'one', 'two', 'zebra', 'four')
    DirectTurns(store).begin(hidden, 'edit', 2, 'claude', 'giraffe', 'mac-dev', 'main', Fork(store.history(hidden)[1].id))
    assert [f['id'] for f in _found(client, 'zebra', limit=1)] == [shown]


def test_an_unanswered_pitch_is_not_in_chat(client, store):
    pitch = actions.propose(store, 'bt', 'Zebra', 'Shall we see the zebra?', [Proposal('memory_write', {}, 'Save it')])
    assert _found(client, 'zebra') == []
    store.add_turn(pitch, 'user', 'Yes')
    assert [f['id'] for f in _found(client, 'zebra')] == [pitch]


def test_a_long_message_is_cut_around_the_match(client, store):
    _talk(store, f"{'before ' * 40}\n\nthe zebra  crossing {'after ' * 60}")
    [found] = _found(client, 'zebra')
    text = found['match']['text']
    assert text.startswith('…') and text.endswith('…') and len(text) < 200
    assert 'the zebra crossing' in text and 'zebra' in text[:60]


def test_the_list_grows_with_the_limit(client, store):
    ids = [_talk(store, f'chat {i}') for i in range(60)][::-1]
    listed = [s['id'] for s in client.get('/sessions').json()]
    assert listed == ids[:50]
    store.add_turn(ids[59], 'user', 'again')  # moves to the top between two loads
    assert [s['id'] for s in client.get('/sessions', params={'limit': 100}).json()] == [ids[59], *ids[:59]]


def test_history_grows_with_the_limit(client, store):
    sid = _talk(store, *[f'm{i}' for i in range(250)])

    def texts(**params):
        return [t['text'] for t in client.get('/history', params={'session_id': sid, **params}).json()]

    assert texts() == [f'm{i}' for i in range(50, 250)]
    assert texts(limit=240) == [f'm{i}' for i in range(10, 250)]
    assert texts(limit=400) == [f'm{i}' for i in range(250)]


@pytest.mark.parametrize('path', ['/sessions?limit=0', '/history?session_id=x&limit=0', f'/sessions?q={"x" * 201}'])
def test_bad_values_are_refused(client, path):
    assert client.get(path).status_code == 422


def test_a_blank_search_lists_everything(client, store):
    sid = _talk(store, 'Hello')
    assert [s['id'] for s in _found(client, '  ')] == [sid]
