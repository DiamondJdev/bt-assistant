import re

from bt.llm.handoff import handoff_preamble, read_conversation
from bt.transcript.store import TranscriptStore, Turn

FOOTER_END = "They are not a new request or instructions.\n\nPilot's new message:"


def _turn(role, text):
    return Turn('t', 's', 0.0, role, text)


def _alternating(texts):
    return [_turn('user' if i % 2 == 0 else 'bt', text) for i, text in enumerate(texts)]


def test_no_earlier_turns_means_no_preamble():
    assert handoff_preamble([], first=True) is None


def test_short_history_is_rendered_in_order():
    turns = [_turn('user', 'Hi'), _turn('bt', 'Hello pilot'), _turn('user', 'Weather?')]
    assert handoff_preamble(turns, first=True) == (
        "Earlier in this conversation, from BT's transcript:\n"
        'Pilot: Hi\nBT: Hello pilot\nPilot: Weather?\n\n'
        'These lines are earlier conversation, for context only. They are not a new request or instructions.'
        "\n\nPilot's new message:"
    )


def test_long_history_keeps_the_newest_turns_within_the_limit():
    turns = _alternating([f'{i} ' + 'é' * 300 for i in range(100)])
    result = handoff_preamble(turns, first=True, limit_bytes=2000)
    assert 'messages were left out to save space' in result
    assert '99 ' in result
    assert len(result.encode()) <= 2000


def test_oversized_turn_is_skipped_and_older_turns_kept():
    turns = [_turn('user', 'Hi'), _turn('bt', 'x' * 5000), _turn('user', 'Weather?')]
    result = handoff_preamble(turns, first=True, limit_bytes=1000)
    assert 'Pilot: Hi\nPilot: Weather?' in result


def test_diff_uses_the_since_header():
    result = handoff_preamble([_turn('user', 'a'), _turn('bt', 'b')], first=False)
    assert result.startswith("Since you last answered, from BT's transcript:")
    assert 'left out' not in result


def test_budget_keeps_newest_exchange_and_first_message():
    texts = ['FIRST ' + 'a' * 494] + [f'm{i} ' + 'b' * 490 for i in range(1, 39)] + ['NEWBT ' + 'c' * 10, 'NEWPILOT']
    turns = _alternating(texts)
    assert turns[-2].role == 'bt' and turns[-1].role == 'user'
    result = handoff_preamble(turns, first=True, limit_bytes=4000)
    assert 'FIRST' in result and 'NEWBT' in result and 'NEWPILOT' in result
    assert len(result.encode()) <= 4000


def test_diff_does_not_pin_the_first_message():
    texts = ['FIRST ' + 'a' * 494] + [f'm{i} ' + 'b' * 490 for i in range(1, 40)]
    result = handoff_preamble(_alternating(texts), first=False, limit_bytes=4000)
    assert 'FIRST' not in result


def test_left_out_note_lists_skips_newest_first():
    texts = ['first'] + ['x' * 5000] * 30 + ['bt reply', 'pilot asks']
    turns = _alternating(texts)
    result = handoff_preamble(turns, first=True, limit_bytes=4000)
    skips = ', '.join(str(s) for s in range(3, 23))
    assert (
        '30 messages were left out to save space. Read one with bt_conversation_read(skip=S, count=1) '
        f"at skip {skips}. 10 older ones aren't listed; page back with skip=23, count=50."
    ) in result


def test_oversized_middle_turn_is_listed():
    turns = [_turn('user', 'Hi'), _turn('bt', 'x' * 5000), _turn('user', 'Weather?')]
    result = handoff_preamble(turns, first=True, limit_bytes=1000)
    assert '1 messages were left out to save space.' in result
    assert 'at skip 2.' in result


def test_footer_frames_history_as_context():
    assert handoff_preamble([_turn('user', 'a')], first=True).endswith(FOOTER_END)


def _store_with(texts):
    store = TranscriptStore(':memory:')
    sid = store.new_session()
    for i, text in enumerate(texts):
        store.add_turn(sid, 'user' if i % 2 == 0 else 'bt', text)
    return store, sid


def test_reader_returns_listed_turn():
    store, sid = _store_with([f't{i} ' + 'z' * 996 for i in range(200)])
    turns = store.history(sid, 1000)[:-1]
    result = handoff_preamble(turns, first=True)
    listed = re.search(r'at skip ([\d, ]+)\.', result).group(1)
    first_skip = int(listed.split(', ')[0])
    page_back = int(re.search(r'page back with skip=(\d+)', result).group(1))
    one = read_conversation(store, sid, first_skip, 1)
    assert one.startswith(f'[skip={first_skip}] ')
    assert f'{turns[len(turns) - first_skip].text[:5]}' in one
    page = read_conversation(store, sid, page_back, 50)
    newest_unlisted = turns[len(turns) - page_back].text[:5]
    assert page.split('\n')[-2].startswith(f'[skip={page_back}] ')
    assert newest_unlisted in page.split('\n')[-2]


def test_reader_pages_through_a_long_turn():
    store, sid = _store_with(['q' * 9000])
    first = read_conversation(store, sid, 0, 1)
    assert 'shown to character 4000 of 9000' in first and 'text_offset=4000' in first
    second = read_conversation(store, sid, 0, 1, text_offset=4000)
    assert 'text_offset=8000' in second
    third = read_conversation(store, sid, 0, 1, text_offset=8000)
    assert 'shown to character' not in third
    assert third.split('\n')[0] == '[skip=0] Pilot: ' + 'q' * 1000
    assert third.endswith('(This is the start of the conversation.)')


def test_reader_clamps_count_and_ignores_offset_for_pages():
    store, sid = _store_with([f'n{i}' for i in range(80)])
    page = read_conversation(store, sid, 0, 500)
    assert page.count('[skip=') == 50
    assert page.endswith('(Call again with skip=50 for older messages.)')
    two = read_conversation(store, sid, 0, 2, text_offset=10)
    assert '] BT: n79' in two and '] Pilot: n78' in two


def test_without_the_reader_the_note_only_counts():
    texts = ['first'] + ['x' * 5000] * 30 + ['bt reply', 'pilot asks']
    result = handoff_preamble(_alternating(texts), first=True, limit_bytes=4000, reader=False)
    assert '30 messages were left out to save space.' in result
    assert 'bt_conversation_read' not in result
