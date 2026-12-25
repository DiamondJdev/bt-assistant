"""What every subscription provider must do, played from recorded sessions of its real CLI."""

import asyncio
import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from bt import config
from bt.llm import claude
from bt.llm.claude import ClaudeProvider
from bt.llm.codex import CodexProvider
from bt.llm.codex_rpc import AppServer
from bt.llm.provider import Ask, Conversation, FileAccess, Provider, Reply, TurnFailed, TurnInput, TurnIO
from bt.llm.status import STATUS
from bt.llm.telemetry import TurnMetrics
from bt.llm.turns import run_turn
from fakes.claude_replay import ReplayTransport
from fakes.codex_replay import FAKE_CODEX, FIXTURES, fake_argv, read_log, sent, use_fixture

RESETS_AT = {'claude': 4_000_000_000, 'codex': 1_900_000_000}  # in the usage_limit recordings
FAKE_CLAUDE = os.path.join(os.path.dirname(__file__), 'fakes', 'claude')


@dataclass(frozen=True)
class Rig:
	provider: Provider
	replies: list[str]  # what the recording says in each turn
	refusals: Callable[[], int]  # how often the CLI was told no
	interrupts: Callable[[], int]
	resumed: Callable[[], list[str | None]]  # the session each connection asked for


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
	monkeypatch.setenv('BT_CLAUDE_BIN', FAKE_CLAUDE)
	monkeypatch.setenv('BT_CODEX_BIN', FAKE_CODEX)
	monkeypatch.setenv('BT_DB_PATH', str(tmp_path / 'bt.sqlite3'))
	monkeypatch.setattr(config, '_config', None)
	STATUS._cache.clear()
	STATUS._limited.clear()
	STATUS.rejected.clear()
	yield
	monkeypatch.setattr(config, '_config', None)
	STATUS._cache.clear()
	STATUS._limited.clear()


# Text from separate items is kept apart, as after a tool call.
def spoken(chunks: list[tuple[str, str]]) -> str:
	items: dict[str, str] = {}
	for item, text in chunks:
		items[item] = items.get(item, '') + text
	return '\n\n'.join(items.values()).strip()


def claude_rig(monkeypatch, name: str) -> Rig:
	path = Path(__file__).parent / 'fixtures' / 'claude' / f'{name}.ndjson'
	turns, message = [[]], ''
	for line in map(json.loads, path.read_text().splitlines()):
		event = line.get('event', {})
		if line.get('replay') in ('end_turn', 'reconnect'):
			turns.append([])
		elif event.get('type') == 'message_start':
			message = event['message']['id']
		elif event.get('delta', {}).get('type') == 'text_delta':
			turns[-1].append((f'{message}:{event["index"]}', event['delta']['text']))
	transports, resumed = [], []
	client = claude.ClaudeSDKClient

	def opening(options, transport):
		resumed.append(options.resume)
		return client(options, transport=transport)

	def transport():
		transports.append(ReplayTransport(path, connection=len(transports)))
		return transports[-1]

	monkeypatch.setattr(claude, 'ClaudeSDKClient', opening)
	return Rig(
		ClaudeProvider(transport), [spoken(turn) for turn in turns],
		lambda: sum(r['behavior'] == 'deny' for t in transports for r in t.permission_results),
		lambda: sum(w.get('request', {}).get('subtype') == 'interrupt' for t in transports for w in t.writes),
		lambda: resumed,
	)


def codex_rig(monkeypatch, tmp_path, server: AppServer, name: str) -> Rig:
	def recorded(name):
		return [json.loads(line) for line in (FIXTURES / f'{name}.ndjson').read_text().splitlines()]

	lines = recorded(name)
	if name == 'interrupt':
		# The recording stops there. A plain turn on the same thread follows it.
		text = recorded('text')
		lines = [
			*lines[:lines.index({'replay': 'expect', 'method': 'thread/unsubscribe'})],
			*text[text.index({'replay': 'expect', 'method': 'turn/start'}):],
		]
	turns = []
	for line in lines:
		if line.get('method') == 'turn/start':
			turns.append([])
		elif line.get('method') == 'item/agentMessage/delta':
			turns[-1].append((line['params']['itemId'], line['params']['delta']))
	log = use_fixture(monkeypatch, tmp_path, lines)
	monkeypatch.setattr('bt.llm.codex_rpc.APP_SERVER', server)  # the status check uses the shared one

	def resumed():
		opened = [m for m in read_log(log) if m.get('method') in ('thread/start', 'thread/resume')]
		return [m['params'].get('threadId') for m in opened]

	return Rig(
		CodexProvider(server, server), [spoken(turn) for turn in turns],
		lambda: sum(m.get('result') == {'decision': 'decline'} for m in read_log(log)),
		lambda: len(sent(log, 'turn/interrupt')),
		resumed,
	)


def contract(name: str):
	"""Runs a test on both providers, with the recording called `name`."""
	def decorate(fn):
		@pytest.mark.parametrize('key', ['claude', 'codex'])
		def wrapper(monkeypatch, tmp_path, key):
			async def play():
				server = AppServer(fake_argv)
				rig = claude_rig(monkeypatch, name) if key == 'claude' else codex_rig(monkeypatch, tmp_path, server, name)
				try:
					await fn(rig, tmp_path)
				finally:
					await server.close()
			asyncio.run(asyncio.wait_for(play(), 15))
		return wrapper
	return decorate


def talk(rig: Rig, session, io: TurnIO | None = None, on_delta=None):
	return run_turn(session, rig.provider.key, TurnInput('Hi', 'NOTE', []), io or TurnIO(), on_delta)


@contract('text')
async def test_text_streams_and_completes(rig, tmp_path):
	chunks = []

	async def on_delta(chunk):
		chunks.append(chunk)

	session = await rig.provider.open_session(Conversation('s1', None), None)
	result = await talk(rig, session, on_delta=on_delta)
	assert result.text == rig.replies[0] != ''
	assert ''.join(chunks).strip() == result.text
	assert result.steps == ()
	assert session.native_ref and not session.dead
	await session.close()


@contract('tool')
async def test_a_tool_call_becomes_a_step(rig, tmp_path):
	session = await rig.provider.open_session(Conversation('s1', None), None)
	result = await talk(rig, session)
	assert result.text == rig.replies[0] != ''
	assert result.steps == ({'kind': 'tool', 'name': 'memory_search', 'worked': True},)
	await session.close()


@contract('approval_declined')
async def test_a_declined_command_is_refused_and_the_turn_goes_on(rig, tmp_path):
	asked = []

	async def decline(question: Ask) -> Reply:
		asked.append(question)
		return Reply(False)

	conv = Conversation('s1', None, files=FileAccess(str(tmp_path), 'read-only'))
	session = await rig.provider.open_session(conv, None)
	result = await talk(rig, session, TurnIO(ask=decline))
	assert [question.kind for question in asked] == ['command'] and asked[0].title
	assert rig.refusals() == 1
	assert result.text == rig.replies[0] != ''
	assert result.steps == ()  # the app already shows its own no
	await session.close()


@contract('interrupt')
async def test_an_interrupt_leaves_the_session_ready_for_the_next_turn(rig, tmp_path):
	started, telemetry = asyncio.Event(), TurnMetrics('t1')

	async def on_delta(chunk):
		started.set()

	session = await rig.provider.open_session(Conversation('s1', None), None)
	turn = asyncio.create_task(talk(rig, session, TurnIO(telemetry=telemetry), on_delta))
	await started.wait()
	turn.cancel()  # what Stop does
	with pytest.raises(asyncio.CancelledError):
		await turn
	assert telemetry.calls[0].values['status'] == 'cancelled'
	assert rig.interrupts() == 1 and not session.dead
	assert (await talk(rig, session)).text == rig.replies[1] != ''
	await session.close()


@contract('crash_mid_turn')
async def test_a_crash_fails_the_turn_and_every_later_one(rig, tmp_path):
	session = await rig.provider.open_session(Conversation('s1', None), None)
	with pytest.raises(TurnFailed) as caught:
		await talk(rig, session)
	assert (caught.value.failure.kind, caught.value.output) == ('crashed', True)
	assert session.dead
	with pytest.raises(TurnFailed) as caught:
		await asyncio.wait_for(talk(rig, session), 1)
	assert (caught.value.failure.kind, caught.value.output) == ('crashed', False)
	await session.close()


@contract('resume')
async def test_a_closed_session_resumes_by_its_reference(rig, tmp_path):
	conv = Conversation('s1', None)
	session = await rig.provider.open_session(conv, None)
	assert (await talk(rig, session)).text == rig.replies[0] != ''
	ref = session.native_ref
	await session.close()
	session = await rig.provider.open_session(conv, ref)
	assert (await talk(rig, session)).text == rig.replies[1] != ''
	assert session.native_ref == ref
	assert rig.resumed() == [None, ref]
	await session.close()


@contract('usage_limit')
async def test_a_usage_limit_says_when_it_resets(rig, tmp_path):
	session = await rig.provider.open_session(Conversation('s1', None), None)
	with pytest.raises(TurnFailed) as caught:
		await talk(rig, session)
	failure = caught.value.failure
	assert (failure.kind, failure.reset_at) == ('usage_limit', RESETS_AT[rig.provider.key])
	assert STATUS._limited[rig.provider.key] == failure.reset_at
	assert (await STATUS.get(rig.provider.key)).status == 'limited'
	await session.close()
