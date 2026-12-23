import asyncio
import re

from bt.llm import handoff
from bt.llm.handoff import budget, handoff_preamble, read_conversation
from bt.llm.turns import _handoff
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


def test_left_out_note_lists_positions_newest_first():
    texts = ['first'] + ['x' * 5000] * 30 + ['bt reply', 'pilot asks']
    turns = _alternating(texts)
    result = handoff_preamble(turns, first=True, limit_bytes=4000)
    positions = ', '.join(str(p) for p in range(31, 11, -1))
    assert (
        '30 messages were left out to save space. Read one with bt_conversation_read(at=N, count=1) '
        f"at message {positions}. 10 older ones aren't listed; page back with at=11, count=50."
    ) in result


def test_oversized_middle_turn_is_listed():
    turns = [_turn('user', 'Hi'), _turn('bt', 'x' * 5000), _turn('user', 'Weather?')]
    result = handoff_preamble(turns, first=True, limit_bytes=1000)
    assert '1 messages were left out to save space.' in result
    assert 'at message 2.' in result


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
    listed = re.search(r'at message ([\d, ]+)\.', result).group(1)
    first = int(listed.split(', ')[0])
    page_back = int(re.search(r'page back with at=(\d+)', result).group(1))
    one = read_conversation(store, sid, first, 1)
    assert one.startswith(f'[message {first}] ')
    assert turns[first - 1].text[:5] in one and turns[first - 1].text[:5] not in result
    page = read_conversation(store, sid, page_back, 50)
    assert page.split('\n')[-2].startswith(f'[message {page_back}] ')
    assert turns[page_back - 1].text[:5] in page.split('\n')[-2]


def test_reader_pages_through_a_long_turn():
    store, sid = _store_with(['q' * 9000])
    first = read_conversation(store, sid, 1, 1)
    assert 'shown to character 4000 of 9000' in first and 'text_offset=4000' in first
    second = read_conversation(store, sid, 1, 1, text_offset=4000)
    assert 'text_offset=8000' in second
    third = read_conversation(store, sid, 1, 1, text_offset=8000)
    assert 'shown to character' not in third
    assert third.split('\n')[0] == '[message 1] Pilot: ' + 'q' * 1000
    assert third.endswith('(This is the start of the conversation.)')


def test_reader_clamps_count_and_ignores_offset_for_pages():
    store, sid = _store_with([f'n{i}' for i in range(80)])
    page = read_conversation(store, sid, 80, 500)
    assert page.count('[message ') == 50
    assert page.endswith('(Call again with at=30 for older messages.)')
    two = read_conversation(store, sid, 80, 2, text_offset=10)
    assert '] BT: n79' in two and '] Pilot: n78' in two


def test_without_the_reader_the_note_only_counts():
    texts = ['first'] + ['x' * 5000] * 30 + ['bt reply', 'pilot asks']
    result = handoff_preamble(_alternating(texts), first=True, limit_bytes=4000, reader=False)
    assert '30 messages were left out to save space.' in result
    assert 'bt_conversation_read' not in result


def test_listed_message_stays_the_same_after_more_exchanges():
    store, sid = _store_with([f't{i} ' + 'z' * 996 for i in range(200)])
    seen = store.history(sid, 1000)[49]
    store.set_native_ref(sid, 'claude', 'r', seen_turn_id=seen.id)
    preamble = asyncio.run(_handoff(store, sid, 'claude'))
    listed = int(re.search(r'at message (\d+)', preamble).group(1))
    expected = store.history(sid, 1000)[listed - 1].text
    assert expected[:5] not in preamble
    before = read_conversation(store, sid, listed, 1)
    assert expected[:5] in before
    for text in ['more', 'reply', 'again', 'reply again']:
        store.add_turn(sid, 'user', text)
    assert read_conversation(store, sid, listed, 1) == before


def test_reader_refuses_positions_outside_the_conversation():
    store, sid = _store_with(['a', 'b'])
    assert read_conversation(store, sid, 3, 1) == 'There is no message 3. This conversation has messages 1 to 2.'
    assert read_conversation(store, sid, 0, 1).startswith('There is no message 0.')


def test_messages_that_never_arrived_are_counted_as_left_out():
    turns = _alternating(['a', 'b', 'c'])
    result = handoff_preamble(turns, first=True, start=4, omitted=3)
    assert '3 messages were left out to save space.' in result and 'at message 3, 2, 1.' in result
    tight = handoff_preamble(turns, first=True, start=100, omitted=99, limit_bytes=800)
    assert '99 messages were left out' in tight and len(tight.encode()) <= 800


def test_history_gets_what_the_request_leaves():
    room = budget(20_000, 'x' * 3_000, 'é' * 1_500)  # 1,000 tokens each
    assert (room.needed, room.window, room.fits) == (18_000, 20_000, True)
    assert room.history_bytes == 6_000
    assert budget(None).window == 128_000 and budget(None).history_bytes == handoff.HANDOFF_BYTES
    assert budget(None, 'four').needed == 16_000 + 2  # rounded up


def test_a_request_that_does_not_fit_leaves_nothing_for_history():
    room = budget(20_000, 'x' * 12_003)
    assert not room.fits and room.needed == 20_001 and room.history_bytes == 0
    assert handoff_preamble(_alternating(['a', 'b']), first=True, limit_bytes=room.history_bytes) is None


def test_the_model_hears_of_history_even_when_none_of_it_fits():
    result = handoff_preamble([], first=True, start=8, omitted=7)
    assert '7 messages were left out' in result and 'at message 7, 6' in result
