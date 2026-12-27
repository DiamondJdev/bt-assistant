import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from bt.llm import sessions, turns
from bt.llm.provider import Failure, TextDelta, TurnEnd
from bt.llm.sessions import SessionManager
from bt.llm.status import STATUS
from bt.transcript import store as store_module
from bt.transcript.store import TranscriptStore
from fakes.provider import FakeProvider

SCRIPT = Path(__file__).resolve().parent.parent / 'scripts' / 'smoke_provider.py'
spec = importlib.util.spec_from_file_location('smoke_provider', SCRIPT)
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)

OK = [TextDelta('m', 0, 'ready'), TurnEnd('completed')]
DOWN = [TurnEnd('failed', Failure('usage_limit', 'limit', True))]


@pytest.mark.parametrize('claude, codex, code', [([OK, OK], [OK], 0), ([DOWN, OK], [OK, OK], 1)])
def test_switch_passes_only_when_each_provider_answers_its_own_turn(monkeypatch, capsys, claude, codex, code):
	async def ready(key):
		return SimpleNamespace(key=key, status='ready')
	store = TranscriptStore(':memory:')
	monkeypatch.setattr(STATUS, 'get', ready)
	monkeypatch.setattr(store_module, '_STORE', store)
	monkeypatch.setattr(turns, '_handoff', turns._handoff)  # the script replaces it
	providers = {'claude': FakeProvider(claude, 'claude'), 'codex': FakeProvider(codex, 'codex')}
	monkeypatch.setattr(sessions, 'SESSIONS', SessionManager(providers))
	assert asyncio.run(smoke.switch()) == code
	assert ('asked=codex answered=codex preamble_bytes=' in capsys.readouterr().out) is (code == 0)
	store.close()
