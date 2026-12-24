"""Temporary chat: what its turns may see, which CLIs may run them, and what they leave behind."""

import asyncio
import json
import os
import tempfile
from pathlib import Path

import pytest

from bt.companion import direct, temporary
from bt.config import get_config
from bt.llm.claude import claude_options, private_options
from bt.llm.provider import Conversation
from fakes.codex_replay import until
from test_companion_direct import Claude, claude_lines, root, sync  # noqa: F401  (root is a fixture)

BODY = {
    'temporary': True, 'provider': 'claude', 'session_id': 'temporary', 'revision': 3, 'seen_revision': 0,
    'history': [{'role': 'user', 'text': 'My code word is plum'}, {'role': 'bt', 'text': 'Noted.'}, {'role': 'user', 'text': 'Say it'}],
}


@pytest.fixture(autouse=True)
def scratch(monkeypatch, tmp_path, root):  # noqa: F811
    scratch = tmp_path / 'tmp'
    scratch.mkdir()
    monkeypatch.setattr(tempfile, 'tempdir', str(scratch))
    monkeypatch.setitem(temporary.TESTED, 'claude', frozenset({'2.1.330'}))  # what the fake CLI says it is
    return scratch


def use(monkeypatch, provider):
    monkeypatch.setitem(direct._PROVIDERS, 'claude', provider)
    return provider


async def run(body=BODY):
    frames = []

    async def send(kind, id, **body):
        frames.append((kind, body))

    return await direct.start_turn({'id': 't1', 'body': body}, send), frames


def files(folder):
    return [p for p in folder.rglob('*') if p.is_file()]


@sync
async def test_a_turn_gets_the_chat_and_nothing_else(monkeypatch, tmp_path, root, scratch):  # noqa: F811
    memory = root / 'memory'
    memory.mkdir()
    (memory / 'plum.md').write_text('---\nname: plum\ndescription: Say it: the plum secret\ntype: user\n---\nthe plum secret\n')
    provider = use(monkeypatch, Claude(tmp_path, claude_lines(text='Plum')))
    folders = []
    monkeypatch.setattr(provider, 'open_session', spy(provider.open_session, lambda conv: folders.append(Path(conv.private_dir))))
    ended, frames = await run()
    assert ended == {'status': 'completed', 'text': 'Plum', 'native_ref': None}
    assert frames == [('delta', {'text': 'Plum'})]
    prompt = json.dumps([w for w in provider.transports[0].writes if w['type'] == 'user'])
    assert 'My code word is plum' in prompt and 'Say it' in prompt
    assert 'secret' not in prompt and 'bt_conversation_read' not in prompt
    # Its folder was private, and went with it.
    assert folders[0].is_relative_to(temporary.parent()) and not folders[0].exists()
    assert files(scratch) == [] and not Path(get_config().db_path).exists()


def spy(real, seen):
    async def call(conv, ref):
        seen(conv)
        folder = Path(conv.private_dir)
        assert folder.stat().st_mode & 0o777 == 0o700
        (folder / 'left.jsonl').write_text('x')
        return await real(conv, ref)
    return call


def test_the_cli_is_told_to_keep_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv('BT_OPERATOR_NAME', 'Someone')
    regular = claude_options(Conversation('s', None), 'ref', {'type': 'sdk'}, ['mcp__bt__x'], None)
    made = private_options(regular, str(tmp_path))
    assert 'no-session-persistence' in made.extra_args and made.resume is None
    assert made.tools == [] and made.setting_sources == [] and made.mcp_servers == {} and made.allowed_tools == []
    for name in ('CLAUDE_CONFIG_DIR', 'TMPDIR', 'CLAUDE_CODE_TMPDIR'):
        assert Path(made.env[name]).is_relative_to(tmp_path)
    assert Path(made.cwd).is_relative_to(tmp_path) and Path(made.cwd).is_dir()
    assert made.env['CLAUDE_CODE_DISABLE_AUTO_MEMORY'] == '1' and made.env['CLAUDE_CODE_SKIP_PROMPT_HISTORY'] == '1'
    assert os.uname().nodename not in made.system_prompt and 'memory_search' not in made.system_prompt
    assert 'temporary chat' in made.system_prompt
    # The regular ones didn't change.
    assert regular.resume == 'ref' and 'CLAUDE_CONFIG_DIR' not in regular.env and not regular.extra_args


@sync
async def test_the_shared_start_frame_runs(monkeypatch, tmp_path):
    provider = use(monkeypatch, Claude(tmp_path, claude_lines(text='Hi')))
    live = json.loads((Path(__file__).parent / 'fixtures/companion/v1.json').read_text())['live']
    ended, _ = await run(live['temporary start']['body'])
    assert ended['status'] == 'completed' and provider.opened[-1][0].model == 'opus'


@pytest.mark.parametrize('extra', [
    {'resume_ref': 'native-1'}, {'context': 'Tuesday'}, {'actions': [{'id': 'a1'}]},
    {'attachments': [{'name': 'a.txt', 'media_type': 'text/plain', 'path': '/tmp/a.txt'}]}, {'seen_revision': 1}, {'temporary': 'yes'}, {'revision': 4},
    {'tools': [{'name': 'calendar_list_events', 'description': 'List.', 'parameters': {}}]},
])
@sync
async def test_anything_from_outside_the_chat_is_refused(monkeypatch, tmp_path, extra):
    provider = use(monkeypatch, Claude(tmp_path, claude_lines(text='x')))
    ended, _ = await run(BODY | extra)
    assert ended['code'] == 'invalid' and provider.opened == []


@pytest.mark.parametrize('version', ['2.1.331', None])
def test_only_checked_versions_pass(version):
    assert temporary.problem('claude', '2.1.330') is None
    assert temporary.problem('claude', version)
    assert 'Codex' in temporary.problem('codex', '0.175.0')


@sync
async def test_an_unchecked_version_never_starts(monkeypatch, tmp_path):
    provider = use(monkeypatch, Claude(tmp_path, claude_lines(text='x')))
    await direct.status({'provider': 'claude'})  # the old version is now cached
    monkeypatch.setenv('FAKE_CLAUDE_VERSION', '9.9.9 (Claude Code)')
    ended, _ = await run()
    assert ended['code'] == 'temporary_unavailable' and '9.9.9' in ended['message']
    assert not any(conv.private_dir for conv, _ in provider.opened)
    said = await direct.status({'provider': 'claude', 'refresh': True})
    assert '9.9.9' in said['temporary']['problem']


@sync
async def test_codex_is_refused_before_it_starts(monkeypatch):
    class Never:
        key = 'codex'

        def __getattr__(self, name):
            raise AssertionError(name)

    monkeypatch.setitem(direct._PROVIDERS, 'codex', Never())
    ended, _ = await run(BODY | {'provider': 'codex'})
    assert ended['code'] == 'temporary_unavailable'


@sync
async def test_a_message_that_does_not_fit_is_refused(monkeypatch, tmp_path):
    provider = use(monkeypatch, Claude(tmp_path, claude_lines(text='x')))
    ended, _ = await run(BODY | {'revision': 1, 'history': [{'role': 'user', 'text': 'x' * 600_000}]})
    assert ended['code'] == 'too_large' and provider.opened == []


def said(size):
    return {'role': 'user', 'text': 'x' * size}


@sync
async def test_a_long_chat_is_sent_whole(monkeypatch, tmp_path):
    provider = use(monkeypatch, Claude(tmp_path, claude_lines(text='x')))
    history = [said(70_000), {'role': 'bt', 'text': 'Read.'}, said(5)]
    ended, _ = await run(BODY | {'history': history})
    prompt = json.dumps([w for w in provider.transports[0].writes if w['type'] == 'user'])
    assert ended['status'] == 'completed' and 'x' * 70_000 in prompt and 'left out' not in prompt


@sync
async def test_a_chat_too_long_to_send_whole_is_refused(monkeypatch, tmp_path):
    provider = use(monkeypatch, Claude(tmp_path, claude_lines(text='x')))
    ended, _ = await run(BODY | {'history': [said(600_000), {'role': 'bt', 'text': 'Read.'}, said(5)]})
    assert ended['code'] == 'too_large' and provider.opened == []


@sync
async def test_a_missing_cli_is_not_called_an_unchecked_version(monkeypatch, tmp_path):
    use(monkeypatch, Claude(tmp_path, claude_lines(text='x')))
    monkeypatch.setenv('BT_CLAUDE_BIN', str(tmp_path / 'missing'))
    found = await direct.status({'provider': 'claude', 'refresh': True})
    assert found['provider']['status'] == 'error' and found['temporary'] == {'problem': None}
    ended, _ = await run()
    assert ended['code'] != 'temporary_unavailable' and ended['status'] == 'failed'


@pytest.mark.parametrize('how', ['cancel', 'crash'])
@sync
async def test_a_turn_cut_short_leaves_nothing(monkeypatch, tmp_path, scratch, how):
    rows = claude_lines(text='half')
    rows = [*rows[:-1], {'replay': 'wait_interrupt'}, {**rows[-1], 'is_error': True}]
    provider = use(monkeypatch, Claude(tmp_path, rows, die=3 if how == 'crash' else None))
    monkeypatch.setattr(provider, 'open_session', spy(provider.open_session, lambda conv: None))
    task = asyncio.create_task(run())
    if how == 'cancel':
        await until(lambda: files(scratch))
        await asyncio.sleep(0.1)
        task.cancel()
    ended, _ = await task
    assert ended['status'] == ('interrupted' if how == 'cancel' else 'failed') and ended['native_ref'] is None
    assert files(scratch) == []


@sync
async def test_a_sweep_removes_only_this_profiles_folders(scratch):
    async with temporary.private_folder() as folder:
        other = scratch / 'bt-temporary-another'
        other.mkdir()
        (folder / 'x').write_text('x')
        temporary.sweep()
        assert not folder.exists() and other.exists()
    temporary.sweep()  # nothing there is fine
