from bt.llm.handoff import history_preamble
from bt.transcript.store import Turn


def _turn(role, text):
    return Turn('t', 's', 0.0, role, text)


def test_no_earlier_turns_means_no_preamble():
    assert history_preamble([]) is None


def test_short_history_is_rendered_in_order():
    turns = [_turn('user', 'Hi'), _turn('bt', 'Hello pilot'), _turn('user', 'Weather?')]
    assert history_preamble(turns) == (
        "Earlier in this conversation, from BT's transcript:\n"
        'Pilot: Hi\nBT: Hello pilot\nPilot: Weather?'
    )


def test_long_history_keeps_the_newest_turns():
    turns = [_turn('user' if i % 2 == 0 else 'bt', f'{i} ' + 'é' * 300) for i in range(100)]
    result = history_preamble(turns, limit_bytes=2000)
    assert result.startswith('Older messages were left out.')
    assert '99 ' in result
    assert len(result.encode()) <= 2000 + 100


def test_oversized_turn_is_skipped_and_older_turns_kept():
    turns = [_turn('user', 'Hi'), _turn('bt', 'x' * 5000), _turn('user', 'Weather?')]
    result = history_preamble(turns, limit_bytes=1000)
    assert result.startswith('Older messages were left out.')
    assert 'Pilot: Hi\nPilot: Weather?' in result
