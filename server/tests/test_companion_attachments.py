"""Files, reasoning, refusals and compaction on turns the Mac runs."""

import asyncio
import base64
import json

import pytest

from bt import config
from bt.companion import direct
from bt.llm import capabilities, claude_models
from bt.llm.capabilities import Controls
from bt.llm.claude import model_info
from bt.llm.codex_rpc import AppServer
from bt.llm.codex import CodexProvider
from bt.llm.handoff import budget, handoff_preamble, read_conversation
from bt.llm.provider import Conversation, Declined, File, Reasoning, TextDelta, TurnEnd, TurnInput, TurnIO
from bt.llm.files import message_text
from bt.llm.status import ProviderStatus
from bt.transcript.store import TranscriptStore, Turn
from fakes.claude_replay import ReplayTransport
from fakes.codex_replay import sent, use_fixture
from test_companion_direct import SESSION, THREAD, TURN, Claude, claude_lines, codex_lines, collect, root, sync  # noqa: F401

PNG = b'\x89PNG\r\n\x1a\npixels'
SONNET = {'value': 'sonnet', 'resolvedModel': 'claude-sonnet-5-5', 'supportedEffortLevels': ['low', 'high']}
OLD = {'value': 'old', 'resolvedModel': 'claude-sonnet-5', 'supportedEffortLevels': ['low', 'high']}


@pytest.fixture
def provider(monkeypatch, tmp_path):
    class Fake(Claude):
        async def models(self):
            self.controls = Controls('supported')
            return [model_info(SONNET), model_info(OLD)]

        async def status(self):
            return ProviderStatus('claude', True, '2', True, 'pro', 'ready')

    def make(rows=None):
        made = Fake(tmp_path, rows or claude_lines(text='Seen'))
        monkeypatch.setitem(direct._PROVIDERS, 'claude', made)
        capabilities._LISTED.clear()
        return made
    return make


def staged(root, data, name, media_type):
    # The app starts the companion in `<profile>/companion` and stages files in `<profile>/attachments`.
    path = root.parent / 'attachments' / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(data)
    return {'name': name, 'media_type': media_type, 'path': str(path)}


def start(*files, model='sonnet', **more):
    return {'id': 't1', 'body': {
        'provider': 'claude', 'session_id': 's1', 'history': [{'role': 'user', 'text': 'Look'}],
        'revision': 1, 'seen_revision': 0, 'model': model, 'attachments': list(files), **more,
    }}


def asked(files, **more):
    return {'provider': 'claude', 'model': 'sonnet', 'text': 'Look', 'attachments': files, **more}


async def ignore(*args, **kwargs):
    pass


# -- files --

@sync
async def test_a_revoked_sign_in_is_refused_before_anything_is_sent(provider, root, monkeypatch):
    made = provider()

    async def signed_out():
        return ProviderStatus('claude', True, '2', False, None, 'error')
    monkeypatch.setattr(made, 'status', signed_out)
    image = staged(root, PNG, 'a.png', 'image/png')
    assert await direct.fit(asked([image])) == {'code': 'auth'}
    assert (await direct.start_turn(start(image), ignore))['code'] == 'auth'
    assert await direct.compact({'provider': 'claude', 'session_id': 's1', 'resume_ref': 'r'}) == {'code': 'auth'}

def test_only_checked_models_take_images():
    checked, other = claude_models.applied([model_info(SONNET), model_info(OLD)])
    assert checked.input_types == ('text', 'image') and checked.file_limits == {'image': 7_500_000}
    assert other.input_types is None and other.file_limits is None
    assert not {'native', 'image_tokens', 'summaries'} & checked.wire().keys()


def test_files_count_before_history_does():
    room = budget(100_000, 'x' * 3_000, image_tokens=2 * 4_784)
    assert room.needed == 16_000 + 1_000 + 9_568
    assert not budget(20_000, image_tokens=4_784).fits


@sync
async def test_fit_counts_files_and_refuses_images_it_has_no_figure_for(provider, root):
    provider()
    image, notes = staged(root, PNG, 'a.png', 'image/png'), staged(root, b'n' * 600_000, 'notes.txt', 'text/plain')
    plain, pictured = await direct.fit(asked([])), await direct.fit(asked([image]))
    assert pictured['needed'] >= plain['needed'] + 4_784
    assert (await direct.fit(asked([notes])))['fits'] is False
    assert await direct.fit(asked([image], model='old')) == {'code': 'unsupported_attachment'}
    # No model chosen means the CLI's own default, which it didn't mark here.
    assert await direct.fit(asked([image], model=None)) == {'code': 'unsupported_model'}
    assert 'fits' in await direct.fit(asked([staged(root, b'hi', 'b.txt', 'text/plain')], model='old'))


@pytest.mark.parametrize('broken', [
    {'path': '/etc/hosts'}, {'path': '../attachments/../secret'}, {'path': 'attachments/b.txt'}, {'path': 3}, {'media_type': 'application/pdf'}, {'name': ''},
])
@sync
async def test_a_file_outside_the_profile_is_never_read(provider, root, broken):
    made = provider()
    (root.parent / 'secret').write_bytes(b'no')
    file = staged(root, b'hi', 'b.txt', 'text/plain') | broken
    assert await direct.fit(asked([file])) == {'code': 'invalid'}
    assert (await direct.start_turn(start(file), ignore))['code'] == 'invalid'
    assert made.opened == []


@sync
async def test_a_staged_file_that_is_gone_has_its_own_code(provider, root):
    made = provider()
    file = staged(root, b'hi', 'b.txt', 'text/plain')
    (root.parent / 'attachments/b.txt').unlink()
    assert await direct.fit(asked([file])) == {'code': 'attachment_missing'}
    assert (await direct.start_turn(start(file), ignore))['code'] == 'attachment_missing'
    assert made.opened == []


@sync
async def test_claude_gets_images_as_blocks_and_text_in_the_message(provider, root):
    made = provider()
    files = staged(root, PNG, 'a.png', 'image/png'), staged(root, 'olá'.encode(), 'n.txt', 'text/plain')
    ended = await direct.start_turn(start(*files), ignore)
    assert ended['status'] == 'completed'
    [content] = [w['message']['content'] for w in made.transports[0].writes if w.get('type') == 'user']
    assert content[0] == {'type': 'image', 'source': {
        'type': 'base64', 'media_type': 'image/png', 'data': base64.b64encode(PNG).decode(),
    }}
    text = content[1]['text']
    assert text.index('Look') < text.index('"a.png"') < text.index('"n.txt"') < text.index('olá')
    options = made.opened[0][0]
    assert options.summaries is True


@sync
async def test_the_start_refuses_an_unchecked_image_too(provider, root):
    made = provider()
    ended = await direct.start_turn(start(staged(root, PNG, 'a.png', 'image/png'), model='old'), ignore)
    assert ended == {'status': 'failed', 'code': 'unsupported_attachment'} and made.opened == []


@sync
async def test_codex_gets_text_files_in_the_message(monkeypatch, tmp_path):
    log = use_fixture(monkeypatch, tmp_path, codex_lines(text='x'))
    server = AppServer()
    turn = TurnInput('Look', 'NOTE', [], files=(File('n.txt', 'text/plain', b'inside'),))
    async for event in direct.stream_direct(CodexProvider(server), Conversation('s1', None), turn, TurnIO(), None):
        pass
    [item] = sent(log, 'turn/start')[0]['params']['input']
    assert item['text'] == message_text(turn) and 'inside' in item['text']
    await server.close()


# -- earlier files --

def test_history_names_files_without_their_contents(tmp_path):
    turns = [Turn('1', 's', 0, 'user', 'Look', attachments=({'name': 'a.png'}, {'name': 'n.txt'})), Turn('2', 's', 0, 'bt', 'Seen')]
    assert 'Pilot: Look [attached: a.png, n.txt]\nBT: Seen' in handoff_preamble(turns, first=True)
    parsed = direct._parse(start(history=[
        {'role': 'user', 'text': 'Look', 'attachments': ['a.png']}, {'role': 'bt', 'text': 'Seen'}, {'role': 'user', 'text': 'And?'},
    ], revision=3)['body'])
    assert 'Pilot: Look [attached: a.png]' in parsed.preamble(None)


# -- what the provider reports --

def thinking(text, index=0):
    return {'type': 'stream_event', 'uuid': 'u', 'session_id': SESSION, 'parent_tool_use_id': None, 'event': {
        'type': 'content_block_delta', 'index': index, 'delta': {'type': 'thinking_delta', 'thinking': text},
    }}


@sync
async def test_claude_reasoning_refusals_and_compaction_are_reported(provider):
    rows = claude_lines(text='Done')
    made = provider([
        rows[0], thinking('Weighing '), thinking('it'), thinking('Next', 1),
        {'type': 'system', 'subtype': 'compact_boundary', 'session_id': SESSION, 'uuid': 'u', 'compact_metadata': {'trigger': 'auto'}},
        {'replay': 'can_use_tool', 'tool_name': 'Bash', 'input': {'command': 'secret'}}, *rows[1:],
    ])
    frames = []

    async def send(kind, id, **body):
        frames.append((kind, body))

    assert (await direct.start_turn(start(), send))['text'] == 'Done'
    assert frames == [
        ('activity', {'step': 'reasoning', 'item': ':0', 'text': 'Weighing '}),
        ('activity', {'step': 'reasoning', 'item': ':0', 'text': 'it'}),
        ('activity', {'step': 'reasoning', 'item': ':1', 'text': 'Next'}),
        ('activity', {'step': 'compacted'}),
        ('activity', {'step': 'declined', 'name': 'Bash'}),
        ('delta', {'text': 'Done'}),
    ]
    assert made.opened[0][0].summaries is True


@sync
async def test_codex_reasoning_summaries_are_reported(monkeypatch, tmp_path):
    rows = codex_lines(text='x')
    ids = {'threadId': THREAD, 'turnId': TURN, 'itemId': 'r'}
    rows[4:4] = [
        {'method': 'item/reasoning/summaryTextDelta', 'params': {**ids, 'summaryIndex': 0, 'delta': 'Look'}},
        {'method': 'item/reasoning/textDelta', 'params': {**ids, 'contentIndex': 0, 'delta': 'raw'}},
    ]
    use_fixture(monkeypatch, tmp_path, rows)
    server = AppServer()
    events = await collect(CodexProvider(server), Conversation('s1', None))
    assert events[0] == Reasoning('r:0', 'Look') and isinstance(events[1], TextDelta)
    await server.close()


@sync
async def test_a_codex_request_bt_declines_is_reported(monkeypatch, tmp_path):
    use_fixture(monkeypatch, tmp_path, codex_lines(text='x'))
    server = AppServer()
    session = await CodexProvider(server).open_session(Conversation('s1', None), None)
    session._in_turn = True
    await session.on_request('item/commandExecution/requestApproval', {'command': 'cat ~/.ssh/id_rsa'})
    assert await anext(session.events()) == Declined('command')
    await server.close()


# -- compaction --

def compaction(*between):
    rows = claude_lines()
    return [rows[0], *between, rows[-1]]


BOUNDARY = {'type': 'system', 'subtype': 'compact_boundary', 'session_id': SESSION, 'uuid': 'u', 'compact_metadata': {'trigger': 'manual'}}


@sync
async def test_a_compaction_that_hangs_is_given_up(provider, monkeypatch):
    provider(compaction(BOUNDARY))
    closed = []

    async def hangs(*_):
        try:
            await asyncio.Event().wait()
            yield
        finally:
            closed.append(True)

    async def supported(*_):
        return Controls(compaction='supported')
    monkeypatch.setattr(direct, 'stream_direct', hangs)
    monkeypatch.setattr(capabilities, 'controls', supported)
    monkeypatch.setattr(direct, 'COMPACT_SECONDS', 0.05, raising=False)
    asked = {'provider': 'claude', 'session_id': 's1', 'resume_ref': SESSION}
    assert await asyncio.wait_for(direct.compact(asked), 2) == {'code': 'timeout'}
    assert closed == [True]


@sync
async def test_compaction_is_done_only_when_claude_says_so(provider):
    body = {'provider': 'claude', 'session_id': 's1', 'resume_ref': SESSION, 'model': 'sonnet'}
    made = provider(compaction(BOUNDARY))
    assert await direct.compact(body) == {'native_ref': SESSION}
    assert [w['message']['content'] for w in made.transports[0].writes if w.get('type') == 'user'] == ['/compact']
    assert made.opened[0][1] == SESSION
    provider(compaction())
    assert await direct.compact(body) == {'code': 'failed'}
    provider(claude_lines(error=429))
    assert await direct.compact(body) == {'code': 'usage_limit'}
    assert await direct.compact(body | {'resume_ref': None}) == {'code': 'invalid'}


@sync
async def test_compaction_needs_a_provider_that_has_it(provider, monkeypatch):
    made = provider()

    async def models():
        made.controls = Controls('unsupported')
        return [model_info(SONNET)]
    monkeypatch.setattr(made, 'models', models)
    assert await direct.compact({'provider': 'claude', 'session_id': 's1', 'resume_ref': SESSION}) == {'code': 'unsupported'}
    assert made.opened == []
