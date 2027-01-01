"""When a schedule runs next, and whether a late run still starts. Nothing here touches a database or the clock."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from bt.transcript import schedule_timing
from bt.transcript.schedule_timing import Daily, Every, parse_days

CHICAGO = 'America/Chicago'
EVERY_DAY = tuple(range(7))
WEEKDAYS = (0, 1, 2, 3, 4)
MONDAY = (2027, 1, 4)


def at(year, month, day, hour=0, minute=0, zone=CHICAGO, fold=0):
	return datetime(year, month, day, hour, minute, tzinfo=ZoneInfo(zone), fold=fold).timestamp()


def runs(timing, after, count):
	"""The next runs, each asked for at the moment the one before it was due."""
	found = []
	for _ in range(count):
		after = timing.next_run(after, after)
		found.append(after)
	return found


# -- a time of day --


def test_the_next_run_is_always_later():
	daily = Daily('07:00', EVERY_DAY, CHICAGO)
	assert daily.next_run(at(*MONDAY, 6, 59)) == at(*MONDAY, 7)
	assert daily.next_run(at(*MONDAY, 7)) == at(2027, 1, 5, 7)
	assert daily.next_run(at(*MONDAY, 7) + 0.5) == at(2027, 1, 5, 7)


def test_only_the_chosen_weekdays():
	friday = at(2027, 1, 8, 7)
	assert runs(Daily('07:00', WEEKDAYS, CHICAGO), friday, 2) == [at(2027, 1, 11, 7), at(2027, 1, 12, 7)]
	assert runs(Daily('07:00', (2,), CHICAGO), friday, 2) == [at(2027, 1, 13, 7), at(2027, 1, 20, 7)]


def test_a_time_the_clock_change_skips_runs_at_the_next_valid_minute():
	early = Daily('02:30', EVERY_DAY, CHICAGO)
	assert runs(early, at(2027, 3, 13, 2, 30), 2) == [at(2027, 3, 14, 3, 0), at(2027, 3, 15, 2, 30)]


def test_a_time_the_clock_change_repeats_runs_once():
	early = Daily('01:30', EVERY_DAY, CHICAGO)
	first = at(2027, 11, 7, 1, 30)
	assert runs(early, at(2027, 11, 6, 12), 2) == [first, at(2027, 11, 8, 1, 30)]
	# Asked again between the two, and right at the second one.
	for later in (first + 1800, at(2027, 11, 7, 1, 30, fold=1)):
		assert early.next_run(later) == at(2027, 11, 8, 1, 30)


def test_an_ordinary_run_keeps_its_wall_clock_time_over_a_clock_change():
	spring = runs(Daily('07:00', EVERY_DAY, CHICAGO), at(2027, 3, 13, 6), 2)
	assert spring == [at(2027, 3, 13, 7), at(2027, 3, 14, 7)] and spring[1] - spring[0] == 23 * 3600
	autumn = runs(Daily('07:00', EVERY_DAY, CHICAGO), at(2027, 11, 6, 6), 2)
	assert autumn[1] - autumn[0] == 25 * 3600


def test_a_time_belongs_to_its_own_zone():
	now = at(*MONDAY, 12)  # 3 AM on Tuesday in Tokyo
	assert Daily('07:00', EVERY_DAY, 'Asia/Tokyo').next_run(now) == at(2027, 1, 5, 7, zone='Asia/Tokyo')
	assert Daily('02:00', (1,), 'Asia/Tokyo').next_run(now) == at(2027, 1, 12, 2, zone='Asia/Tokyo')
	# The same schedule, moved to another zone.
	assert Daily('07:00', EVERY_DAY, 'America/New_York').next_run(at(*MONDAY)) == at(*MONDAY, 6)


@pytest.mark.parametrize('late, starts', [(0, True), (3 * 3600 - 1, True), (3 * 3600, False), (80_000, False)])
def test_a_daily_run_starts_only_if_it_is_less_than_three_hours_late(late, starts):
	due = at(*MONDAY, 7)
	assert Daily('07:00', EVERY_DAY, CHICAGO).still_starts(due + late) is starts


def test_a_daily_run_is_late_from_the_newest_time_it_missed():
	monday = Daily('07:00', (0,), CHICAGO)
	assert Daily('07:00', EVERY_DAY, CHICAGO).still_starts(at(*MONDAY, 7) + 2 * 86_400 + 3_600)
	assert not monday.still_starts(at(*MONDAY, 7) + 2 * 86_400 + 3_600)


# -- an interval --


def test_an_interval_counts_from_when_it_was_set():
	assert Every(60).next_run(1_000.0) == 4_600.0


def test_an_interval_runs_once_after_a_long_downtime_and_keeps_its_spacing():
	hourly, due = Every(60), 3_600.0
	assert hourly.still_starts(due + 30 * 86_400)
	assert hourly.next_run(due + 5 * 3_600 + 90, due) == due + 6 * 3_600
	assert hourly.next_run(due, due) == due + 3_600  # never the same moment again
	assert hourly.next_run(due + 29, due) == due + 3_600  # a loop that looks late doesn't push it back


# -- what can't be a timing --


@pytest.mark.parametrize('bad, why', [
	(lambda: Daily('7:00', EVERY_DAY, CHICAGO), 'HH:MM'), (lambda: Daily('24:00', EVERY_DAY, CHICAGO), 'HH:MM'),
	(lambda: Daily('07:60', EVERY_DAY, CHICAGO), 'HH:MM'), (lambda: Daily(700, EVERY_DAY, CHICAGO), 'HH:MM'),
	(lambda: Daily('07:00', (), CHICAGO), 'day'), (lambda: Daily('07:00', (7,), CHICAGO), 'day'),
	(lambda: Daily('07:00', EVERY_DAY, 'Mars/Base'), 'Mars/Base'), (lambda: Daily('07:00', EVERY_DAY, ''), 'time zone'),
	(lambda: Daily('07:00', EVERY_DAY, 'America'), 'America'), (lambda: Daily('07:00', EVERY_DAY, '../etc/passwd'), 'time zone'),
	(lambda: Every(14), '15 minutes'), (lambda: Every(0), '15 minutes'), (lambda: Every(True), 'whole'), (lambda: Every(20.5), 'whole'),
	(lambda: Every(10 ** 12), 'year'),
])
def test_a_bad_timing_says_what_is_wrong(bad, why):
	with pytest.raises(ValueError, match=why):
		bad()


@pytest.mark.parametrize('words, days', [
	('every day', EVERY_DAY), ('daily', EVERY_DAY), ('Weekdays', WEEKDAYS), ('weekends', (5, 6)), ('mon, wed, fri', (0, 2, 4)),
	('Friday and Monday', (0, 4)), ('tues thurs', (1, 3)), ('sundays', (6,)),
])
def test_days_in_words(words, days):
	assert parse_days(words) == days


@pytest.mark.parametrize('words', ['', 'someday', 'mon, blursday', 'mo'])
def test_days_that_are_not_days(words):
	with pytest.raises(ValueError, match='weekdays'):
		parse_days(words)


# -- saving and describing --


@pytest.mark.parametrize('timing, said', [
	(Daily('07:00', WEEKDAYS, CHICAGO), 'Weekdays at 7:00 AM, America/Chicago'),
	(Daily('00:05', EVERY_DAY, CHICAGO), 'Every day at 12:05 AM, America/Chicago'),
	(Daily('12:00', (5, 6), 'UTC'), 'Weekends at 12:00 PM, UTC'),
	(Daily('18:30', (4, 0, 2), 'UTC'), 'Mondays, Wednesdays and Fridays at 6:30 PM, UTC'),
	(Every(60), 'Every hour'), (Every(120), 'Every 2 hours'), (Every(15), 'Every 15 minutes'), (Every(90), 'Every 90 minutes'),
])
def test_a_timing_is_saved_and_described(timing, said):
	assert schedule_timing.from_json(timing.to_json()) == timing
	assert timing.describe() == said
