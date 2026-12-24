"""One provider's record: what it can do and how much is used, as far as it says (docs/superpowers/plans, Shared contracts)."""

import asyncio
import functools
import json
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from bt import config
from bt.companion import direct
from bt.gateway import gateway
from bt.llm import capabilities, sessions
from bt.llm.capabilities import Controls, Model, Observed, Reading, usage_status
from bt.llm.claude import ClaudeProvider, ClaudeSession, controls_from, model_info
from bt.llm.codex import CodexProvider, CodexSession
from bt.llm.codex_rpc import AppServer
from bt.llm.provider import Conversation, TurnEnd, TurnInput, TurnIO
from bt.llm.status import CODEX_CHECK_FAILED, STATUS, ProviderStatus
from fakes.claude_replay import ReplayTransport
from fakes.codex_replay import FIXTURES, fake_argv, sent, use_fixture

CLAUDE = FIXTURES.parent / 'claude'
SIGNED_IN = ProviderStatus('codex', True, '0.175.0', True, 'plus', 'ready')
SIGNED_OUT = ProviderStatus('codex', True, '0.175.0', False, None, 'error')
NOW = 1_700_000_000.0


def sync(fn):
	@functools.wraps(fn)
	def wrapper(*a, **kw):
		return asyncio.run(asyncio.wait_for(fn(*a, **kw), 15))
	return wrapper


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
	monkeypatch.setenv('BT_DB_PATH', str(tmp_path / 'bt.sqlite3'))
	monkeypatch.delenv('BT_PROFILE', raising=False)

	def reset():
		monkeypatch.setattr(config, '_config', None)
		STATUS._cache.clear()
		STATUS._limited.clear()
		STATUS._accounts.clear()
		capabilities._LISTED.clear()
	reset()
	yield
	reset()


def reading(percent=10.0, checked_at=NOW, *, limit='codex', window='primary', resets_at=None, source='session'):
	return Reading(limit, window, 300, percent, resets_at, source, checked_at)


class Fake:
	"""A provider that lists one model that says nothing about itself."""
	key = 'codex'

	def __init__(self, models=(Model('m', 'M'),)):
		self.controls = Controls()
		self.observed = Observed()
		self.listed = 0
		self._models = models

	async def models(self):
		self.listed += 1
		if self._models is None:
			raise RuntimeError('no list')
		return list(self._models)


# -- missing data stays unknown --

@sync
async def test_what_a_provider_does_not_say_stays_unknown():
	record = (await capabilities.report(Fake(), SIGNED_IN)).wire()
	assert record == {
		'host': 'firefly', 'profile': 'default', 'provider': 'codex', 'version': '0.175.0',
		'models': [{
			'id': 'm', 'name': 'M', 'default': False, 'efforts': None, 'default_effort': None,
			'input_types': None, 'context': None, 'file_limits': None, 'auto': None,
		}],
		'controls': {'compaction': 'unknown', 'reasoning_summary': 'unknown'},
		'usage': [],
	}


@sync
async def test_models_that_cannot_be_listed_are_unknown_and_asked_for_again():
	provider = Fake(models=None)
	provider.observed.record(reading())
	record = (await capabilities.report(provider, SIGNED_IN)).wire()
	assert record['models'] is None and len(record['usage']) == 1
	await capabilities.report(provider, SIGNED_IN)
	assert provider.listed == 2


@sync
async def test_models_are_listed_once_per_version():
	provider = Fake()
	await asyncio.gather(*(capabilities.report(provider, SIGNED_IN) for _ in range(3)))
	assert provider.listed == 1
	await capabilities.report(provider, ProviderStatus('codex', True, '0.176.0', True, 'plus', 'ready'))
	assert provider.listed == 2


def test_the_mac_names_its_own_host_and_profile(monkeypatch):
	monkeypatch.setenv('BT_DIRECT', '1')
	monkeypatch.setenv('BT_PROFILE', 'mac-dev')
	monkeypatch.setattr(config, '_config', None)
	record = asyncio.run(capabilities.report(Fake(), SIGNED_IN))
	assert (record.host, record.profile) == ('mac', 'mac-dev')


def test_claude_models_keep_only_what_the_cli_said():
	full = model_info({'value': 'opus', 'displayName': 'Opus', 'supportsEffort': True, 'supportedEffortLevels': ['low', 'high']})
	assert full.efforts == ('low', 'high') and full.default_effort is None and full.input_types is None
	assert model_info({'value': 'x'}).efforts is None
	assert model_info({'value': 'x', 'supportsEffort': False}).efforts == ()
	# The CLI leaves the field out of a model that has no auto mode.
	assert model_info({'value': 'x', 'supportsAutoMode': True}).auto is True and model_info({'value': 'x'}).auto is False


def test_claude_can_compact_only_when_the_cli_lists_the_command():
	assert controls_from({'commands': [{'name': 'compact'}]}).compaction == 'supported'
	assert controls_from({'commands': [{'name': 'clear'}]}).compaction == 'unsupported'
	assert controls_from({}).compaction == 'unknown'
	assert controls_from({'commands': [{'name': 'compact'}]}).reasoning_summary == 'unknown'


@sync
async def test_codex_models_keep_what_the_catalog_said(monkeypatch, tmp_path):
	use_fixture(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'model/list'},
		{'id': '@', 'result': {'data': [
			{'id': 'a', 'model': 'a', 'supportedReasoningEfforts': [{'reasoningEffort': 'low'}], 'defaultReasoningEffort': 'low',
				'inputModalities': ['text', 'image']},
			{'id': 'b'},
		]}},
	])
	server = AppServer(fake_argv)
	a, b = await CodexProvider(server).models()
	assert (a.efforts, a.default_effort, a.input_types) == (('low',), 'low', ('text', 'image'))
	assert (b.efforts, b.default_effort, b.input_types) == (None, None, None)
	await server.close()


# -- freshness --

def test_a_reading_is_current_for_five_minutes():
	assert usage_status(None, NOW) == 'unavailable'
	assert usage_status(reading(), NOW + 299) == 'current'
	assert usage_status(reading(), NOW + 300) == 'stale'


def test_a_reading_is_stale_once_its_window_resets():
	assert usage_status(reading(resets_at=NOW + 10), NOW + 9) == 'current'
	assert usage_status(reading(resets_at=NOW + 10), NOW + 10) == 'stale'


# -- which reading wins --

def test_a_late_reading_cannot_replace_a_newer_one():
	observed = Observed()
	observed.record(reading(40.0, NOW, source='account'))
	observed.record(reading(10.0, NOW - 1))
	observed.record(reading(20.0, NOW))
	assert [r.used_percent for r in observed.usage] == [40.0]
	observed.record(reading(50.0, NOW + 1))
	assert [r.used_percent for r in observed.usage] == [50.0]


def test_a_reading_replaces_only_its_own_limit_and_window():
	observed = Observed()
	observed.record(reading(1.0))
	observed.record(reading(2.0, window='secondary'))
	observed.record(reading(3.0, NOW + 1, limit='other'))
	assert {(r.limit_id, r.window): r.used_percent for r in observed.usage} == {
		('codex', 'primary'): 1.0, ('codex', 'secondary'): 2.0, ('other', 'primary'): 3.0,
	}


@pytest.mark.parametrize('held_reset, new_reset, later, percent, reset', [
	(NOW + 60, NOW + 60, 10, 82.0, NOW + 60),
	(NOW + 60, None, 10, 82.0, NOW + 60),
	(NOW + 60, NOW + 9000, 10, None, NOW + 9000),  # another window: nobody has said how much of it is used
	(NOW + 5, None, 10, None, None),  # its window has ended
	# With no reset time known, a 300-minute window ends within 300 minutes.
	(None, NOW + 60, 10, 82.0, NOW + 60),
	(None, None, 10, 82.0, None),
	(None, NOW + 18_001, 10, None, NOW + 18_001),
	(None, None, 18_000, None, None),
])
def test_an_update_without_a_percentage_keeps_the_last_one_until_the_reset(held_reset, new_reset, later, percent, reset):
	observed = Observed()
	observed.record(reading(82.0, NOW, resets_at=held_reset))
	observed.record(reading(None, NOW + later, resets_at=new_reset))
	[kept] = observed.usage
	assert (kept.used_percent, kept.resets_at) == (percent, reset)
	assert kept.checked_at == (NOW if percent else NOW + later)  # an old percentage never looks new


def test_a_clock_set_back_does_not_block_new_readings():
	observed, now = Observed(), time.time()
	observed.record(reading(40.0, now + 3600))
	assert usage_status(observed.usage[0], now) == 'stale'
	observed.record(reading(50.0, now))
	assert [r.used_percent for r in observed.usage] == [50.0]


@sync
async def test_signing_out_drops_every_reading():
	provider = Fake()
	provider.observed.record(reading())
	assert await capabilities.report(provider, SIGNED_OUT) is None
	assert (await capabilities.report(provider, SIGNED_IN)).usage == ()


@sync
async def test_another_account_does_not_inherit_readings():
	def as_account(n):
		return ProviderStatus('claude', True, '2', True, 'pro', 'ready', account=n)
	provider = Fake()
	await capabilities.report(provider, as_account(1))
	provider.observed.record(reading())
	assert len((await capabilities.report(provider, as_account(1))).usage) == 1
	assert (await capabilities.report(provider, as_account(2))).usage == ()


@sync
async def test_a_check_that_failed_is_not_a_sign_out():
	provider = Fake()
	provider.observed.record(reading())
	failed = ProviderStatus('codex', True, None, False, None, 'error', message=CODEX_CHECK_FAILED)
	assert await capabilities.report(provider, failed) is None
	assert len((await capabilities.report(provider, SIGNED_IN)).usage) == 1


def reads(results, delay=0.0):
	"""Observed over a read that gives each result in turn, and the list of reads made."""
	made = []

	async def read():
		made.append(True)
		await asyncio.sleep(delay)
		return results[len(made) - 1]
	return Observed(read), made


@sync
async def test_a_failed_read_is_tried_again_sooner(monkeypatch):
	clock = [NOW]
	monkeypatch.setattr(capabilities, 'time', SimpleNamespace(time=lambda: clock[0]))
	observed, made = reads([False, True, True, True])
	for after, expected in ((0, 1), (29, 1), (30, 2), (329, 2), (330, 3), (-1000, 4)):  # the last: the clock was set back
		clock[0] = NOW + after
		await observed.refresh()
		assert len(made) == expected


@sync
async def test_a_slow_read_does_not_hold_up_the_record(monkeypatch):
	monkeypatch.setattr(capabilities, 'READ_WAIT_SECS', 0.05)
	observed, made = reads([True, True], delay=0.4)
	provider = Fake()
	provider.observed = observed
	began = time.monotonic()
	assert (await capabilities.report(provider, SIGNED_IN)).usage == ()
	assert time.monotonic() - began < 0.3 and len(made) == 1
	# Asked for by the owner: waits for a read that began after that.
	await observed.refresh(force=True)
	assert time.monotonic() - began > 0.7 and len(made) == 2


# -- Codex --

def limits(percent, **more):
	return {'limitId': 'codex', 'primary': {'usedPercent': percent, 'windowDurationMins': 300, 'resetsAt': 4_000_000_000}, 'secondary': None, **more}


async def codex_with(monkeypatch, tmp_path, lines):
	log = use_fixture(monkeypatch, tmp_path, lines)
	server = AppServer(fake_argv)
	provider = CodexProvider(server)
	await server.ensure()
	return log, server, provider


@sync
async def test_codex_usage_is_kept_by_limit_and_window(monkeypatch, tmp_path):
	_, server, provider = await codex_with(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'account/rateLimits/read'},
		{'id': '@', 'result': {'rateLimits': limits(99), 'rateLimitsByLimitId': {
			'codex': limits(5, secondary={'usedPercent': 15, 'windowDurationMins': 10080, 'resetsAt': None}),
			'spark': limits(70, limitId=None),
		}}},
	])
	await provider.observed.refresh()
	assert {(r.limit_id, r.window, r.window_minutes, r.used_percent, r.resets_at, r.source) for r in provider.observed.usage} == {
		('codex', 'primary', 300, 5.0, 4_000_000_000.0, 'account'),
		('codex', 'secondary', 10080, 15.0, None, 'account'),
		('spark', 'primary', 300, 70.0, 4_000_000_000.0, 'account'),
	}
	await server.close()


@sync
async def test_a_full_read_drops_limits_codex_no_longer_has(monkeypatch, tmp_path):
	_, server, provider = await codex_with(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'account/rateLimits/read'}, {'id': '@', 'result': {'rateLimits': limits(5)}},
		{'replay': 'expect', 'method': 'account/rateLimits/read'},
		{'id': '@', 'result': {'rateLimits': limits(6), 'rateLimitsByLimitId': {'codex': limits(6)}}},
	])
	provider.observed.record(reading(checked_at=1_700_000_000.0, window='secondary'))
	# The older reply shows one limit, so it can't say what is gone.
	await provider.observed.refresh(force=True)
	assert len(provider.observed.usage) == 2
	await provider.observed.refresh(force=True)
	assert [(r.window, r.used_percent) for r in provider.observed.usage] == [('primary', 6.0)]
	await server.close()


@sync
async def test_another_models_spent_limit_is_not_the_reset_time(monkeypatch, tmp_path):
	_, server, provider = await codex_with(monkeypatch, tmp_path, [])
	soon, later = time.time() + 3600, time.time() + 6 * 86400
	provider.observed.record(reading(100.0, limit='spark', resets_at=later))
	assert await provider.reset_at() is None
	provider.observed.record(reading(100.0, resets_at=soon))
	assert await provider.reset_at() == soon
	await server.close()


@sync
async def test_an_update_codex_sent_earlier_loses_to_a_later_read(monkeypatch, tmp_path):
	_, server, provider = await codex_with(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'account/rateLimits/read'}, {'id': '@', 'result': {'rateLimits': limits(40)}},
		{'replay': 'expect', 'method': 'go'},
		{'method': 'account/rateLimits/updated', 'params': {'rateLimits': limits(10)}, 'emittedAtMs': int((time.time() - 60) * 1000)},
		{'id': '@', 'result': {}},
	])
	await provider.observed.refresh()
	await server.request('go', None)
	assert [r.used_percent for r in provider.observed.usage] == [40.0]
	await server.close()


@sync
async def test_codex_usage_is_read_at_most_every_five_minutes(monkeypatch, tmp_path):
	log, server, provider = await codex_with(monkeypatch, tmp_path, [])
	await asyncio.gather(provider.observed.refresh(), provider.observed.refresh())
	assert len(sent(log, 'account/rateLimits/read')) == 1
	await provider.observed.refresh(force=True)
	assert len(sent(log, 'account/rateLimits/read')) == 2
	await server.close()


@sync
async def test_a_refused_or_slow_read_leaves_usage_unknown_and_codex_running(monkeypatch, tmp_path):
	monkeypatch.setattr('bt.llm.codex.USAGE_READ_SECS', 0.2)
	_, server, provider = await codex_with(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'account/rateLimits/read'}, {'id': '@', 'error': {'code': -32600, 'message': 'x'}},
		{'replay': 'expect', 'method': 'account/rateLimits/read'}, {'replay': 'sleep', 'secs': 0.6}, {'id': '@', 'result': {'rateLimits': limits(1)}},
	])
	await provider.observed.refresh()
	await provider.observed.refresh(force=True)
	assert provider.observed.usage == ()
	# A turn may be running on it.
	assert await server.request('go', None) == {}
	await server.close()


@pytest.mark.parametrize('method, params', [
	('account/updated', {'authMode': None}), ('account/login/completed', {'loginId': 'l', 'success': True}),
])
@sync
async def test_codex_drops_usage_when_the_sign_in_changes(monkeypatch, tmp_path, method, params):
	_, server, provider = await codex_with(monkeypatch, tmp_path, [
		{'replay': 'expect', 'method': 'account/rateLimits/read'},
		{'method': method, 'params': params},
		# Asked for before the change, so it's about the old account.
		{'id': '@', 'result': {'rateLimits': limits(40)}},
	])
	provider.observed.record(reading())
	await provider.observed.refresh(force=True)
	assert provider.observed.usage == ()
	await server.close()


@sync
async def test_a_codex_turn_reports_the_context_window(monkeypatch, tmp_path):
	_, server, provider = await codex_with(monkeypatch, tmp_path, 'text')
	session = await provider.open_session(Conversation('s1', None), None)
	await session.start_turn(TurnInput('hi', 'NOTE', []), TurnIO())
	async for event in session.events():
		if isinstance(event, TurnEnd):
			break
	assert provider.observed.windows == {'gpt-6.2-sol': 475_000}
	assert {(r.window, r.used_percent) for r in provider.observed.usage} == {('primary', 5.0), ('secondary', 15.0)}
	await server.close()


@sync
async def test_a_reported_window_reaches_its_model_only():
	provider = Fake(models=(Model('default', 'D', native='big-1'), Model('m', 'M')))
	await capabilities.report(provider, SIGNED_IN)
	provider.observed.windows = {'big-1': 200_000}
	assert [m.context for m in (await capabilities.report(provider, SIGNED_IN)).models] == [200_000, None]


# -- Claude --

async def claude_usage(tmp_path, info, model_usage=None):
	rows = [json.loads(line) for line in (CLAUDE / 'text.ndjson').read_text().splitlines()]
	for row in rows:
		if row['type'] == 'rate_limit_event':
			row['rate_limit_info'] = info
		if row['type'] == 'result':
			row['modelUsage'] = model_usage or {}
	path = tmp_path / 'claude.ndjson'
	path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
	provider = ClaudeProvider(lambda: ReplayTransport(path))
	session = await provider.open_session(Conversation('s1', None), None)
	await session.start_turn(TurnInput('hi', 'NOTE', []), TurnIO())
	async for event in session.events():
		if isinstance(event, TurnEnd):
			break
	await session.close()
	return provider.observed


@pytest.mark.parametrize('info, expected', [
	# Most events have no utilization, and that isn't zero.
	({'status': 'allowed', 'resetsAt': 4_000_000_000, 'rateLimitType': 'five_hour'}, ('claude', 'five_hour', 300, None)),
	({'status': 'allowed_warning', 'rateLimitType': 'seven_day', 'utilization': 0.82}, ('claude', 'seven_day', 10080, 82.0)),
	({'status': 'allowed', 'rateLimitType': 'seven_day_opus', 'utilization': 0}, ('opus', 'seven_day', 10080, 0.0)),
	({'status': 'allowed', 'rateLimitType': 'five_hour', 'utilization': 'x'}, ('claude', 'five_hour', 300, None)),
	({'status': 'rejected', 'rateLimitType': 'five_hour'}, ('claude', 'five_hour', 300, 100.0)),  # all of it is spent
	({'status': 'allowed', 'rateLimitType': 'new_kind'}, ('new_kind', 'new_kind', None, None)),
	({'status': 'allowed'}, None),
])
@sync
async def test_claude_usage_comes_from_its_turns(tmp_path, info, expected):
	usage = (await claude_usage(tmp_path, info)).usage
	assert [(r.limit_id, r.window, r.window_minutes, r.used_percent) for r in usage] == ([expected] if expected else [])
	assert all(r.source == 'session' and time.time() - r.checked_at < 10 for r in usage)


@sync
async def test_a_claude_turn_reports_the_context_window(tmp_path):
	observed = await claude_usage(tmp_path, {'status': 'allowed'}, {'claude-x': {'contextWindow': 200_000}, 'claude-y': {}})
	assert observed.windows == {'claude-x': 200_000}


@sync
async def test_a_claude_turn_before_the_first_report_still_has_an_owner(tmp_path):
	STATUS._accounts['claude'] = 1
	observed = await claude_usage(tmp_path, {'status': 'allowed', 'rateLimitType': 'five_hour'})
	assert len(observed.usage) == 1
	observed.belongs_to(2)
	assert observed.usage == ()


def claude_answering(usage):
	"""A provider whose CLI answers a usage request, and the CLIs it started."""
	started = []

	def start():
		started.append(ReplayTransport(CLAUDE / 'text.ndjson', answers={'get_usage': usage}))
		return started[-1]
	return ClaudeProvider(start), started


@sync
async def test_claude_usage_is_asked_for_without_a_turn():
	provider, started = claude_answering({'rate_limits_available': True, 'rate_limits': {
		'five_hour': {'utilization': 91, 'resets_at': '2099-12-23T05:29:59.97+00:00'},
		'seven_day': {'utilization': 12, 'resets_at': None},
		'seven_day_opus': None, 'extra_usage': {'is_enabled': False, 'utilization': None}, 'limits': [],
	}})
	await provider.observed.refresh()
	assert [(r.limit_id, r.window, r.window_minutes, r.used_percent, r.resets_at, r.source) for r in provider.observed.usage] == [
		('claude', 'five_hour', 300, 91.0, 4_101_687_000.0, 'account'),
		('claude', 'seven_day', 10080, 12.0, None, 'account'),
	]
	[cli] = started
	assert not [w for w in cli.writes if w['type'] == 'user']
	[asked] = [w['request'] for w in cli.writes if w.get('request', {}).get('subtype') == 'get_usage']
	assert asked['skip_behaviors'] is True


@pytest.mark.parametrize('usage, answered', [
	({}, False),
	({'rate_limits_available': True, 'rate_limits': None}, False),
	({'rate_limits_available': False, 'rate_limits': None}, True),  # this account has no limits to show
	({'rate_limits_available': True, 'rate_limits': {'five_hour': None, 'seven_day': None}}, True),
	({'rate_limits_available': True, 'rate_limits': {'renamed': {'utilization': 91}}}, False),
])
@sync
async def test_claude_usage_that_is_not_reported_stays_unknown(usage, answered):
	provider, _ = claude_answering(usage)
	await provider.observed.refresh()
	assert provider.observed.usage == () and provider.observed._read_ok is answered


@pytest.mark.parametrize('usage, kept', [
	({'rate_limits_available': True, 'rate_limits': {'five_hour': {'utilization': 91}}}, ['five_hour', 'overage']),
	({'rate_limits_available': True, 'rate_limits': {}}, ['five_hour', 'overage']),
	({'rate_limits_available': False, 'rate_limits': None}, []),
])
@sync
async def test_what_claude_turns_reported_is_dropped_only_when_there_are_no_limits(usage, kept):
	provider, _ = claude_answering(usage)
	provider.observed.record(*(reading(limit=name, window=name) for name in ('five_hour', 'overage')))
	provider.observed.record(reading(limit='claude', window='five_hour'))
	await provider.observed.refresh(force=True)
	assert sorted({r.window for r in provider.observed.usage}) == kept


@sync
async def test_a_claude_that_never_starts_does_not_hold_up_a_refresh(monkeypatch):
	provider = ClaudeProvider()
	monkeypatch.setattr('bt.llm.claude.USAGE_READ_SECS', 0.05)
	monkeypatch.setattr(provider, 'open_session', lambda conv, ref: asyncio.sleep(60))
	await asyncio.wait_for(provider.observed.refresh(force=True), 2)
	assert provider.observed.usage == ()


@sync
async def test_usage_already_known_is_shown_without_waiting_for_a_read():
	release = asyncio.Event()
	observed = Observed(release.wait)
	observed.record(reading())
	await asyncio.wait_for(observed.refresh(), 0.5)
	assert observed._reading is not None
	release.set()


@sync
async def test_claude_usage_from_before_a_switch_of_account_is_dropped(monkeypatch):
	provider, _ = claude_answering({})
	provider.observed.belongs_to(1)

	async def usage(session):
		provider.observed.belongs_to(2)
		return {'rate_limits_available': True, 'rate_limits': {'five_hour': {'utilization': 91}}}
	monkeypatch.setattr(ClaudeSession, 'usage', usage)
	await provider.observed.refresh()
	assert provider.observed.usage == ()


@sync
async def test_a_missing_claude_model_list_is_unknown(monkeypatch):
	provider = ClaudeProvider()

	async def opened(conv, ref):
		return SimpleNamespace(server_info=lambda: asyncio.sleep(0, {}), close=lambda: asyncio.sleep(0))
	monkeypatch.setattr(provider, 'open_session', opened)
	assert (await capabilities.report(provider, SIGNED_IN)).models is None


# -- where it's read --

@sync
async def test_the_companion_sends_the_record(monkeypatch):
	provider = Fake()
	provider.status = lambda: asyncio.sleep(0, SIGNED_IN)
	provider.observed.record(reading(5.0, time.time()))
	monkeypatch.setitem(direct._PROVIDERS, 'codex', provider)
	body = await direct.status({'provider': 'codex'})
	assert body['capabilities']['usage'][0] | {'checked_at': 0} == {
		'limit_id': 'codex', 'window': 'primary', 'window_minutes': 300, 'used_percent': 5.0, 'resets_at': None,
		'status': 'current', 'source': 'session', 'checked_at': 0,
	}


def test_the_shared_fixture_is_a_record_python_would_send():
	sent_to_mac = json.loads((FIXTURES.parent / 'companion/v1.json').read_text())['live']['status']['body']['capabilities']
	models = [Model(**m) for m in sent_to_mac['models']]
	usage = [Reading(**{k: v for k, v in r.items() if k != 'status'}) for r in sent_to_mac['usage']]
	record = capabilities.Capabilities(**{**sent_to_mac, 'models': models, 'usage': usage, 'controls': Controls(**sent_to_mac['controls'])})
	again = record.wire()
	assert again.keys() == sent_to_mac.keys()
	assert [m.keys() for m in again['models']] == [m.keys() for m in sent_to_mac['models']]
	assert [r.keys() for r in again['usage']] == [r.keys() for r in sent_to_mac['usage']]


def test_firefly_exposes_its_own_providers(monkeypatch):
	providers = {}
	for key in ('claude', 'codex'):
		providers[key] = Fake()
		providers[key].key = key
	providers['claude'].status = lambda: asyncio.sleep(0, ProviderStatus('claude', True, '2', True, 'pro', 'ready'))
	providers['codex'].status = lambda: asyncio.sleep(0, SIGNED_OUT)
	monkeypatch.setattr(sessions.SESSIONS, '_providers', providers)
	claude, codex = TestClient(gateway.app).get('/providers/capabilities').json()
	assert claude['provider']['key'] == 'claude' and claude['capabilities']['host'] == 'firefly'
	assert claude['capabilities']['models'][0]['efforts'] is None
	assert codex['provider']['signed_in'] is False and codex['capabilities'] is None


def test_claudes_default_is_shown_as_the_model_it_stands_for():
	from bt.llm.claude import listed

	raw = [
		{'value': 'default', 'displayName': 'Default (recommended)', 'resolvedModel': 'big-2'},
		{'value': 'big', 'displayName': 'Big 2', 'resolvedModel': 'big-2'},
		{'value': 'small', 'displayName': 'Small', 'resolvedModel': 'small-1'},
	]
	assert [(m.id, m.default) for m in listed(raw)] == [('big', True), ('small', False)]
	# Without its own row, or a word on what it is, the default is the only way to that model.
	assert [m.id for m in listed([raw[0], raw[2]])] == ['default', 'small']
	assert [m.id for m in listed([{'value': 'default'}, {'value': 'big'}])] == ['default', 'big']


@sync
async def test_codex_says_how_full_the_thread_is(monkeypatch, tmp_path):
	from bt.llm.provider import ContextUse

	session = CodexSession(SimpleNamespace(model=None, server=None, observed=Observed()), 't', Conversation('s', None), 'm')
	assert await session.context_used() is None
	session._usage({'tokenUsage': {'last': {'totalTokens': 17_686}, 'total': {'totalTokens': 30_938}, 'modelContextWindow': 475_000}})
	assert await session.context_used() == ContextUse(17_686, 475_000)
	assert session._provider.observed.windows == {'m': 475_000}
