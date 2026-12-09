"""Helpers for tests that drive the fake `codex app-server` (tests/fakes/codex)."""

import asyncio
import json
import os
from pathlib import Path

FAKE_CODEX = os.path.join(os.path.dirname(__file__), 'codex')
FIXTURES = Path(__file__).resolve().parent.parent / 'fixtures' / 'codex'


def use_fixture(monkeypatch, tmp_path, lines_or_name) -> Path:
	"""Point the fake at a fixture (a list of dicts or a name under fixtures/codex) and return its log path."""
	if isinstance(lines_or_name, str):
		fixture = FIXTURES / f'{lines_or_name}.ndjson'
	else:
		fixture = tmp_path / 'fixture.ndjson'
		fixture.write_text(''.join(json.dumps(line) + '\n' for line in lines_or_name))
	log = tmp_path / 'codex.log'
	log.write_text('')
	monkeypatch.setenv('FAKE_CODEX_FIXTURE', str(fixture))
	monkeypatch.setenv('FAKE_CODEX_LOG', str(log))
	return log


def read_log(log: Path) -> list[dict]:
	return [json.loads(line) for line in log.read_text().splitlines() if line.strip()]


def sent(log: Path, method: str) -> list[dict]:
	return [m for m in read_log(log) if m.get('method') == method]


async def until(check, secs: float = 3.0):
	"""Wait until check() is truthy and return it; fail after secs."""
	for _ in range(int(secs / 0.01)):
		value = check()
		if value:
			return value
		await asyncio.sleep(0.01)
	raise AssertionError('condition not met in time')


def fake_argv() -> list[str]:
	return [FAKE_CODEX, 'app-server']
