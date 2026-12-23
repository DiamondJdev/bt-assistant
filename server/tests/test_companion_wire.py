import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from bt.companion import direct, wire

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/companion/v1.json').read_text())


class Writer:
    def __init__(self):
        self.data = b''

    def write(self, data):
        self.data += data

    async def drain(self):
        await asyncio.sleep(0)

    @property
    def frames(self):
        return [json.loads(line) for line in self.data.splitlines()]


def frame(kind, id='t1', **body):
    return {'v': 1, 'type': kind, 'id': id, 'body': body}


def lines(*frames):
    return b''.join(json.dumps(f).encode() + b'\n' for f in frames)


async def run(*chunks, eof=True, pause=0.0):
    reader, writer = asyncio.StreamReader(limit=wire.MAX_LINE_BYTES), Writer()
    serving = asyncio.create_task(wire.serve(reader, writer))
    for chunk in chunks:
        reader.feed_data(chunk)
        await asyncio.sleep(pause)
    if eof:
        reader.feed_eof()
    await asyncio.wait_for(serving, 5)
    return writer.frames


@pytest.fixture
def starts(monkeypatch):
    seen = []

    async def start_turn(asked, send):
        seen.append(asked['id'])
        await asyncio.Event().wait()

    monkeypatch.setattr(wire, 'start_turn', start_turn)
    return seen


def test_bad_version_closes_before_provider_start(starts):
    frames = asyncio.run(run(lines({**frame('start'), 'v': 2}, frame('start', 't2')), eof=False))
    assert starts == []
    assert [(f['type'], f['body']) for f in frames[1:]] == [('error', {'code': 'unsupported_version'})]


def test_a_good_start_reaches_the_provider(starts):
    asyncio.run(run(lines(frame('start')), pause=0.01))
    assert starts == ['t1']


@pytest.mark.parametrize('raw', [
    b'not json\n', b'[]\n', b'\n', b'\xff\n', b'[' * 200_000 + b'\n', b'{"v": true, "type": "status", "id": "a", "body": {}}\n',
    lines({**frame('nope')}), lines({**frame('start'), 'id': ''}), lines({**frame('start'), 'id': 'x' * 129}),
    lines({**frame('start'), 'body': []}), b'x' * (wire.MAX_LINE_BYTES + 1),
])
def test_malformed_input_ends_the_connection(starts, raw):
    frames = asyncio.run(run(raw, lines(frame('start')), eof=False, pause=0.01))
    assert starts == []
    assert [f['type'] for f in frames] == ['ready', 'error']


def test_each_turn_ends_once(starts):
    frames = asyncio.run(run(
        lines(frame('start'), frame('interrupt'), frame('interrupt')),  # cancelled before it gets to run
        lines(frame('start', 't2')), lines(frame('interrupt', 't2')), lines(frame('interrupt', 't2')),
        lines(frame('start', 't3')), pause=0.01,
    ))
    ends = [(f['id'], f['body']) for f in frames if f['type'] == 'ended']
    assert ends == [(id, {'status': 'interrupted'}) for id in ('t1', 't2', 't3')]


def test_a_second_interrupt_leaves_cleanup_alone(monkeypatch):
    cleaned = []

    async def start_turn(asked, send):
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0.05)
            cleaned.append(asked['id'])

    monkeypatch.setattr(wire, 'start_turn', start_turn)
    asyncio.run(run(lines(frame('start')), lines(frame('interrupt')), lines(frame('interrupt')), pause=0.01))
    assert cleaned == ['t1']


def test_a_repeated_id_does_not_start_twice(starts):
    frames = asyncio.run(run(lines(frame('start')), lines(frame('start'), frame('status', 's')), pause=0.01))
    assert starts == ['t1']
    assert frames[1:3] == [frame('error', code='conflict'), frame('status', 's', active=['t1'])]


def test_a_crash_is_a_failed_turn_without_details(monkeypatch):
    async def start_turn(asked, send):
        raise RuntimeError('private words')

    monkeypatch.setattr(wire, 'start_turn', start_turn)
    frames = asyncio.run(run(lines(frame('start')), pause=0.01))
    assert frames[1:] == [frame('ended', status='failed', code='failed')]


def test_a_turn_that_ignores_cancellation_cannot_hold_shutdown(monkeypatch):
    async def start_turn(asked, send):
        while True:
            try:
                await asyncio.sleep(0.5)
                return {'status': 'completed'}
            except asyncio.CancelledError:
                pass

    monkeypatch.setattr(wire, 'start_turn', start_turn)
    monkeypatch.setattr(wire, 'SHUTDOWN_SECONDS', 0.05, raising=False)

    async def timed():
        begun = asyncio.get_running_loop().time()
        await run(lines(frame('start')), lines(frame('shutdown', 'x')), eof=False, pause=0.01)
        return asyncio.get_running_loop().time() - begun
    assert asyncio.run(timed()) < 0.4


def test_slow_answers_do_not_hold_up_other_frames(monkeypatch):
    async def status(body):
        await asyncio.sleep(0.05)
        return {'provider': {'key': body['provider']}, 'capabilities': None}

    async def auth(body):
        return {'code': 'not_started'} if body['action'] == 'poll' else {'state': 'pending'}

    monkeypatch.setattr(direct, 'status', status)
    monkeypatch.setattr(direct, 'auth', auth)
    frames = asyncio.run(run(lines(
        frame('status', 's1', provider='claude'), frame('auth', 'a1', action='poll'), frame('auth', 'a2', action='start'),
        frame('status', 's2'),
    ), pause=0.1))
    assert sorted(frames[1:4], key=lambda f: f['id']) == [
        frame('error', 'a1', code='not_started'), frame('auth', 'a2', state='pending'), frame('status', 's2', active=[]),
    ]
    assert frames[4] == frame('status', 's1', provider={'key': 'claude'}, capabilities=None)


def test_a_failed_answer_is_an_error_without_details(monkeypatch):
    async def auth(body):
        raise RuntimeError('private words')

    monkeypatch.setattr(direct, 'auth', auth)
    assert asyncio.run(run(lines(frame('auth', 'a')), pause=0.05))[1:] == [frame('error', 'a', code='failed')]


def companion(**env):
    state = tempfile.mkdtemp()  # the companion keeps its files in the folder it starts in
    return subprocess.Popen(
        [sys.executable, '-m', 'bt.companion', '--serve'], cwd=state,
        env={'PATH': '/usr/bin:/bin', 'HOME': state, 'PYTHONPATH': str(Path(__file__).parents[1]), **env},
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )


def test_the_process_matches_the_shared_fixture():
    child = companion()
    for exchange in FIXTURE['exchanges']:
        if exchange['send']:
            child.stdin.write(lines(exchange['send']))
            child.stdin.flush()
        for expected in exchange['receive']:
            assert json.loads(child.stdout.readline()) == expected, exchange['name']
    assert child.stdout.read() == b''
    assert child.wait(10) == 0


def test_the_process_leads_its_group_and_leaves_when_the_app_dies():
    child = companion()
    child.stdout.readline()
    assert os.getpgid(child.pid) == child.pid  # so the app can stop provider processes with it
    child.stdin.close()
    assert child.wait(10) == 0


def test_the_process_leaves_no_temporary_files(tmp_path):
    left = tmp_path / 'bt-temporary-mac-test' / 'turn'
    left.mkdir(parents=True)
    (left / 'x').write_text('x')
    child = companion(TMPDIR=str(tmp_path), BT_PROFILE='mac-test')
    child.stdout.readline()
    child.stdin.close()
    assert child.wait(10) == 0
    assert list(tmp_path.iterdir()) == []


def test_a_provider_process_does_not_outlive_the_companion(tmp_path):
    log = tmp_path / 'codex.log'
    fake = tmp_path / 'codex'
    # profile_env drops the fake's own settings, so they are written into a wrapper.
    fake.write_text(f'#!/bin/sh\necho $$ >> {log}\nexec {sys.executable} {Path(__file__).parent}/fakes/codex "$@"\n')
    fake.chmod(0o755)
    child = companion(PATH=f'{tmp_path}:/usr/bin:/bin')
    child.stdout.readline()
    child.stdin.write(lines(frame('status', 's', provider='codex')))
    child.stdin.flush()
    body = json.loads(child.stdout.readline())['body']
    assert body['provider']['signed_in'] is True
    child.stdin.close()
    assert child.wait(10) == 0
    for pid in log.read_text().split():
        with pytest.raises(ProcessLookupError):
            os.kill(int(pid), 0)


def test_the_process_refuses_api_keys():
    out, err = (child := companion(OPENAI_API_KEY='not-a-real-key')).communicate(timeout=20)
    assert child.returncode == 1 and out == b''
    assert b'OPENAI_API_KEY' in err and b'not-a-real-key' not in err
