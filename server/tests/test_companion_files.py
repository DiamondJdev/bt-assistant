"""A turn that works with files: what the CLI may do, and how it asks the owner."""

import asyncio

import pytest

from bt import config
from bt.companion import direct, tools
from bt.llm.codex import CodexProvider
from bt.llm.codex_rpc import AppServer, files_argv
from bt.llm.file_access import files_note
from bt.llm.provider import Ask, Conversation, FileAccess, FileStep, Reply, TurnInput, TurnIO
from fakes.codex_replay import read_log, sent, until, use_fixture
from test_companion_direct import SESSION, THREAD, TURN, Claude, asked, claude_lines, codex_lines, root, sync  # noqa: F401


@pytest.fixture
def folder(tmp_path):
    folder = tmp_path / 'project'
    folder.mkdir()
    return folder


def files(folder, mode='read-only'):
    return {'folder': str(folder), 'mode': mode}


def tool_rows(name, input, worked=True):
    rows = claude_lines(text='x')
    use = {'type': 'assistant', 'session_id': SESSION, 'uuid': 'u', 'parent_tool_use_id': None, 'message': {
        'role': 'assistant', 'model': 'm', 'content': [{'type': 'tool_use', 'id': 'c1', 'name': name, 'input': input}],
    }}
    result = {'type': 'user', 'session_id': SESSION, 'uuid': 'u', 'parent_tool_use_id': None, 'message': {
        'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'c1', 'content': 'private words', 'is_error': not worked}],
    }}
    return [rows[0], use, result, *rows[1:]]


def asking_rows(name='Bash', input=None):
    rows = claude_lines(text='x')
    return [rows[0], {'replay': 'can_use_tool', 'tool_name': name, 'input': input or {'command': 'make test'}}, *rows[1:]]


def use_claude(monkeypatch, tmp_path, rows):
    provider = Claude(tmp_path, rows)
    monkeypatch.setattr(direct, 'provider_for', lambda key: provider)
    return provider


async def run(answer=None, **body):
    """Runs a start frame. `answer` is what the app says to each question."""
    frames = []

    async def send(kind, id, /, **said):
        frames.append((kind, id, said))
        if kind == 'permission_request' and answer is not None:
            tools.answer(id, answer)
    return await direct.start_turn(asked(**body), send), frames


# -- the start frame --

@pytest.mark.parametrize('bad', [
    {'folder': 'relative', 'mode': 'read-only'}, {'folder': '/no/such/folder', 'mode': 'read-only'}, {'folder': None, 'mode': 'read-only'},
    {'mode': 'read-only'}, 'read-only', [],
])
@sync
async def test_unusable_file_access_is_refused(monkeypatch, tmp_path, bad):
    provider = use_claude(monkeypatch, tmp_path, claude_lines(text='x'))
    ended, _ = await run(files=bad)
    assert ended['code'] == 'invalid' and provider.opened == []


@sync
async def test_an_unknown_mode_is_refused(monkeypatch, tmp_path, folder):
    provider = use_claude(monkeypatch, tmp_path, claude_lines(text='x'))
    assert (await run(files=files(folder, 'anything')))[0]['code'] == 'invalid'
    assert provider.opened == []


@sync
async def test_a_temporary_chat_gets_no_files(monkeypatch, tmp_path, folder):
    provider = use_claude(monkeypatch, tmp_path, claude_lines(text='x'))
    assert (await run(files=files(folder), temporary=True))[0]['code'] == 'invalid'
    assert provider.opened == []


# -- Claude --

def options(monkeypatch):
    seen = []
    from bt.llm import claude as module
    original = module.ClaudeSDKClient

    def client(options, transport=None):
        seen.append(options)
        return original(options, transport=transport)
    monkeypatch.setattr(module, 'ClaudeSDKClient', client)
    return seen


@sync
async def test_claude_works_in_the_folder_with_the_clis_own_mode(monkeypatch, tmp_path, folder):
    seen = options(monkeypatch)
    provider = use_claude(monkeypatch, tmp_path, claude_lines(text='x'))
    ended, _ = await run(files=files(folder))
    assert ended['status'] == 'completed'
    assert seen[0].cwd == str(folder) and seen[0].permission_mode == 'default'
    assert seen[0].tools == ['Read', 'Glob', 'Grep', 'Edit', 'Write', 'Bash']
    assert seen[0].env['CLAUDE_BASH_MAINTAIN_PROJECT_WORKING_DIR'] == '1'  # or the card could name the wrong folder
    assert seen[0].setting_sources == [] and seen[0].strict_mcp_config
    message = next(w for w in provider.transports[0].writes if w.get('type') == 'user')['message']['content']
    assert str(folder) in message


@sync
async def test_without_files_claude_has_no_file_tools(monkeypatch, tmp_path):
    seen = options(monkeypatch)
    use_claude(monkeypatch, tmp_path, claude_lines(text='x'))
    await run()
    assert seen[0].tools == [] and seen[0].cwd == config.get_config().claude_cwd


@pytest.mark.parametrize('answer, behavior, message', [
    ({'allow': True}, 'allow', None), ({'allow': False}, 'deny', 'The owner declined.'),
    ({'allow': False, 'reason': 'Use npm'}, 'deny', 'The owner declined and said: Use npm'), ({}, 'deny', 'The owner declined.'), ({'allow': 'yes'}, 'deny', 'The owner declined.'),
])
@sync
async def test_a_command_waits_for_the_owner(monkeypatch, tmp_path, folder, answer, behavior, message):
    provider = use_claude(monkeypatch, tmp_path, asking_rows())
    ended, frames = await run(answer, files=files(folder))
    request = next(body for kind, _, body in frames if kind == 'permission_request')
    assert request.pop('call').startswith('toolu_')
    assert request == {'turn': 't1', 'kind': 'command', 'title': 'make test', 'text': '', 'folder': ''}
    result = provider.transports[0].permission_results[0]
    assert (result['behavior'], result.get('message')) == (behavior, message)
    assert ended['status'] == 'completed'


@sync
async def test_the_owner_may_take_longer_than_a_tool(monkeypatch, tmp_path, folder):
    monkeypatch.setattr(tools, 'CALL_SECONDS', 0.05)
    provider = use_claude(monkeypatch, tmp_path, asking_rows())
    ids = []

    async def send(kind, id, /, **_):
        if kind == 'permission_request':
            ids.append(id)
    task = asyncio.create_task(direct.start_turn(asked(files=files(folder)), send))
    await until(lambda: ids)
    await asyncio.sleep(0.2)
    assert not task.done()
    tools.answer(ids[0], {'allow': True})
    await task
    assert provider.transports[0].permission_results[0]['behavior'] == 'allow'


@sync
async def test_stopping_denies_what_was_waiting(monkeypatch, tmp_path, folder):
    monkeypatch.setattr(direct, 'DRAIN_SECONDS', 0.2)
    provider = use_claude(monkeypatch, tmp_path, asking_rows())
    ids = []

    async def send(kind, id, /, **_):
        if kind == 'permission_request':
            ids.append(id)
    task = asyncio.create_task(direct.start_turn(asked(files=files(folder)), send))
    await until(lambda: ids)
    task.cancel()
    assert (await asyncio.wait_for(task, 5))['status'] == 'interrupted'
    assert all(r['behavior'] == 'deny' for r in provider.transports[0].permission_results)
    assert ids[0] not in tools._waiting


@sync
async def test_a_skills_script_is_declined_without_asking(monkeypatch, tmp_path, folder):
    from bt.llm.claude import ClaudeSession
    from bt.skill_library import get_skills
    refused = []
    monkeypatch.setattr(ClaudeSession, 'refused', lambda self, call: refused.append(call))
    provider = use_claude(monkeypatch, tmp_path, asking_rows(input={'command': f'sh {get_skills().root}/x/run.sh'}))
    _, frames = await run({'allow': True}, files=files(folder))
    assert not [f for f in frames if f[0] == 'permission_request']
    assert len(refused) == 1 and refused[0].startswith('toolu_')  # or its error would show as a command that ran
    assert provider.transports[0].permission_results[0]['behavior'] == 'deny'


@pytest.mark.parametrize('name, input, title, text', [
    ('Edit', {'file_path': '/p/a.txt', 'old_string': 'one\ntwo', 'new_string': 'three'}, 'Change /p/a.txt', '-one\n-two\n+three'),
    ('Edit', {'file_path': '/p/a.txt', 'old_string': 'a', 'new_string': 'b', 'replace_all': True}, 'Change every match in /p/a.txt', '-a\n+b'),
    ('Write', {'file_path': '/p/a.txt', 'content': 'new'}, 'Create /p/a.txt', '+new'),
])
@sync
async def test_an_edit_shows_what_changes(monkeypatch, tmp_path, folder, name, input, title, text):
    use_claude(monkeypatch, tmp_path, asking_rows(name, input))
    _, frames = await run({'allow': True}, files=files(folder))
    request = next(body for kind, _, body in frames if kind == 'permission_request')
    assert (request['kind'], request['title'], request['text']) == ('edit', title, text)


def test_writing_over_a_file_shows_what_is_lost(folder):
    from bt.llm.file_access import claude_ask
    path = folder / 'a.txt'
    path.write_text('one\ntwo\nthree\n')
    def ask(content):
        return claude_ask('Write', {'file_path': str(path), 'content': content}, str(folder))
    assert (ask('one\n').title, ask('one\n').text) == (f'Replace {path}', ' one\n-two\n-three')
    assert ask('').text == '-one\n-two\n-three'
    assert claude_ask('Write', {'file_path': 'a.txt', 'content': 'x'}, str(folder)).title == f'Replace {path}'  # as the CLI would read it
    for before, after in ((b'one\r\n', 'one\n'), (b'one\n', 'one')):
        path.write_bytes(before)
        assert ask(after).text == 'Line endings change.'
    path.write_bytes(b'one\r\ntwo\r\n')
    assert ask('one\n').text == 'Line endings change.\n one\n-two'
    path.write_bytes(b'\xff\x00')
    assert ask('new').text == "BT can't show what is in the file now.\n+new"


@pytest.mark.parametrize('name, kind', [('Read', 'read'), ('Grep', 'read'), ('Edit', 'edit'), ('Bash', 'command')])
@pytest.mark.parametrize('worked', [True, False])
@sync
async def test_steps_say_only_the_kind(monkeypatch, tmp_path, folder, name, kind, worked):
    use_claude(monkeypatch, tmp_path, tool_rows(name, {'command': 'private words'}, worked))
    _, frames = await run(files=files(folder))
    steps = [body for sort, _, body in frames if sort == 'activity']
    assert steps == [{'step': 'file', 'kind': kind, 'worked': worked, 'call': 'c1'}]


# Claude keeps its sessions by folder, so one can only be shortened from the same place.
@sync
async def test_compacting_happens_in_the_folder(monkeypatch, tmp_path, folder):
    provider = use_claude(monkeypatch, tmp_path, claude_lines(text='x'))

    async def can(*_):
        from bt.llm.capabilities import Controls
        return Controls('supported')
    monkeypatch.setattr(direct.capabilities, 'controls', can)
    await direct.compact({'provider': 'claude', 'session_id': 's1', 'resume_ref': SESSION, 'files': files(folder)})
    assert provider.opened[0][0].files == FileAccess(str(folder), 'read-only')


# -- Codex --

@sync
async def test_codex_uses_its_own_process_for_files(monkeypatch, tmp_path, folder):
    log = use_fixture(monkeypatch, tmp_path, codex_lines(text='x'))
    plain, with_files = AppServer(), AppServer(files_argv)
    provider = CodexProvider(plain, with_files)
    conv = Conversation('s1', None, files=FileAccess(str(folder), 'read-only'))
    events = [e async for e in direct.stream_direct(provider, conv, TurnInput('hi', '', []), TurnIO(), None)]
    params = sent(log, 'thread/start')[0]['params']
    assert events[-1].status == 'completed' and not plain._running() and with_files._running()
    assert (params['cwd'], params['sandbox'], params['approvalPolicy']) == (str(folder), 'read-only', 'untrusted')
    assert params['config']['project_doc_max_bytes'] == 0
    assert read_log(log)[0]['codex_home'] == config.get_config().codex_home
    await with_files.close()


def test_only_the_files_process_has_a_shell(monkeypatch, tmp_path):
    from bt.llm.codex_rpc import default_argv
    for name in ('shell_tool', 'unified_exec'):
        assert f'features.{name}=false' in default_argv() and f'features.{name}=false' not in files_argv()
    for name in ('apps', 'plugins', 'hooks', 'browser_use', 'computer_use'):
        assert f'features.{name}=false' in files_argv()
    # Its own HOME hides the owner's skills from Codex, but commands need the real one.
    assert f'shell_environment_policy.set.HOME="{tmp_path / "home"}"' in files_argv()


async def codex_session(monkeypatch, tmp_path, folder, reply):
    use_fixture(monkeypatch, tmp_path, codex_lines(text='x'))
    server, asks = AppServer(files_argv), []

    async def ask(question):
        asks.append(question)
        return reply
    provider = CodexProvider(AppServer(), server)
    session = await provider.open_session(Conversation('s1', None, files=FileAccess(str(folder), 'read-only')), None)
    session._in_turn, session._turn_id, session.io = True, TURN, TurnIO(ask=ask)
    return server, session, asks


@pytest.mark.parametrize('allow, decision', [(True, 'accept'), (False, 'decline')])
@sync
async def test_codex_asks_about_commands_and_edits(monkeypatch, tmp_path, folder, allow, decision):
    server, session, asks = await codex_session(monkeypatch, tmp_path, folder, Reply(allow))
    command = {'itemId': 'i1', 'command': 'make test', 'cwd': str(folder), 'reason': 'It needs the internet.'}
    assert await session.on_request('item/commandExecution/requestApproval', command) == {'decision': decision}
    session.on_notification('item/started', {'threadId': THREAD, 'turnId': TURN, 'item': {
        'type': 'fileChange', 'id': 'i2', 'changes': [{'path': '/p/a.txt', 'kind': {'type': 'update'}, 'diff': '-one\n+two'}],
    }})
    assert await session.on_request('item/fileChange/requestApproval', {'itemId': 'i2'}) == {'decision': decision}
    assert asks == [
        Ask('command', 'make test', 'It needs the internet.', str(folder), 'i1'), Ask('edit', 'Change /p/a.txt', '-one\n+two', '', 'i2'),
    ]
    await server.close()


@sync
async def test_codex_changes_say_what_they_do(monkeypatch, tmp_path, folder):
    server, session, asks = await codex_session(monkeypatch, tmp_path, folder, Reply(True))
    session.on_notification('item/started', {'threadId': THREAD, 'turnId': TURN, 'item': {'type': 'fileChange', 'id': 'i2', 'changes': [
        {'path': '/p/a.txt', 'kind': {'type': 'delete'}, 'diff': 'one\ntwo\n'},
        {'path': '/p/b.txt', 'kind': {'type': 'add'}, 'diff': 'three\n'},
        {'path': '/p/c.txt', 'kind': {'type': 'update', 'move_path': '/q/c.txt'}, 'diff': ''},
    ]}})
    await session.on_request('item/fileChange/requestApproval', {'itemId': 'i2', 'reason': 'It is outside the folder.'})
    assert asks[0].title == 'Delete /p/a.txt\nCreate /p/b.txt\nMove /p/c.txt to /q/c.txt'
    assert asks[0].text == 'It is outside the folder.\n\nDelete /p/a.txt\n-one\n-two\n\nCreate /p/b.txt\n+three\n\nMove /p/c.txt to /q/c.txt'
    await server.close()


@sync
async def test_a_command_for_the_internet_names_the_host(monkeypatch, tmp_path, folder):
    server, session, asks = await codex_session(monkeypatch, tmp_path, folder, Reply(True))
    await session.on_request('item/commandExecution/requestApproval', {
        'itemId': 'i1', 'command': 'curl x', 'networkApprovalContext': {'host': 'example.com', 'protocol': 'https'},
    })
    assert asks[0].text == 'It connects to example.com.'
    await server.close()


@sync
async def test_a_new_sign_in_replaces_the_files_process_once_it_is_free(monkeypatch, tmp_path, folder):
    server, session, _ = await codex_session(monkeypatch, tmp_path, folder, Reply(True))
    old = server._process
    server.retire()
    await asyncio.sleep(0.05)
    assert old.returncode is None  # a turn is on it
    server.detach(THREAD, session)
    assert not server._running()  # so the next session starts another
    await asyncio.wait_for(old.wait(), 5)
    await server.close()


@sync
async def test_a_sign_in_waits_for_a_session_that_is_opening(monkeypatch, tmp_path, folder):
    use_fixture(monkeypatch, tmp_path, codex_lines(text='x'))
    server = AppServer(files_argv)
    provider, conv = CodexProvider(AppServer(), server), Conversation('s1', None, files=FileAccess(str(folder), 'read-only'))
    call = server._call

    async def signs_in(process, method, *rest):
        if method in ('initialize', 'thread/start'):
            asyncio.get_running_loop().call_soon(server.retire)
        return await call(process, method, *rest)
    monkeypatch.setattr(server, '_call', signs_in)
    session = await provider.open_session(conv, None)
    await asyncio.sleep(0.05)
    old = server._process
    assert old is not None and old.returncode is None
    server.detach(session.native_ref, session)
    assert not server._running()
    await asyncio.wait_for(old.wait(), 5)


@sync
async def test_a_late_answer_to_a_steer_leaves_the_turn_alone(monkeypatch, tmp_path, folder):
    server, session, _ = await codex_session(monkeypatch, tmp_path, folder, Reply(False, 'Use npm'))
    waits = []

    async def late(method, params, timeout=None):
        waits.append(timeout)
        raise TimeoutError
    monkeypatch.setattr(server, 'request', late)
    await session._steer('Use npm', TURN)
    assert waits[0] and server._running()
    await server.close()


@pytest.mark.parametrize('params, retired', [({'authMode': None}, True), ({'authMode': 'chatgpt'}, False), ({}, False)])
def test_signing_out_retires_the_files_process(monkeypatch, params, retired):
    plain, with_files = AppServer(), AppServer(files_argv)
    provider, calls = CodexProvider(plain, with_files), []
    monkeypatch.setattr(with_files, 'retire', lambda: calls.append(1))
    provider._account_updated(params)
    assert bool(calls) == retired


@sync
async def test_codex_never_accepts_what_it_cannot_show(monkeypatch, tmp_path, folder):
    server, session, asks = await codex_session(monkeypatch, tmp_path, folder, Reply(True))
    assert await session.on_request('item/commandExecution/requestApproval', {'itemId': 'i1'}) == {'decision': 'decline'}
    assert await session.on_request('item/fileChange/requestApproval', {'itemId': 'unknown'}) == {'decision': 'decline'}
    changed = {'path': '/p/a.txt', 'kind': {'type': 'update'}, 'diff': '-one'}
    for id, changes in (('i2', [changed]), ('i3', [changed, {'path': '/p/b.txt', 'diff': 'x'}]), ('i4', [])):
        session.on_notification('item/started', {'threadId': THREAD, 'turnId': TURN, 'item': {'type': 'fileChange', 'id': id, 'changes': changes}})
    for params in ({'itemId': 'i2', 'grantRoot': '/p'}, {'itemId': 'i3'}, {'itemId': 'i4'}):  # more than this one change, or a part not shown
        assert await session.on_request('item/fileChange/requestApproval', params) == {'decision': 'decline'}
    typed = {'itemId': 'i1', 'command': 'python3', 'kind': 'writeStdin'}  # what it would type isn't there
    assert await session.on_request('item/commandExecution/requestApproval', typed) == {'decision': 'decline'}
    assert asks == []
    await server.close()


@pytest.mark.parametrize('item, step', [
    ({'type': 'commandExecution', 'status': 'completed', 'exitCode': 0}, FileStep('command', True)),
    ({'type': 'commandExecution', 'status': 'failed'}, FileStep('command', False)),
    ({'type': 'fileChange', 'status': 'completed'}, FileStep('edit', True)),
    ({'type': 'commandExecution', 'status': 'declined'}, None),
])
@sync
async def test_codex_steps(monkeypatch, tmp_path, folder, item, step):
    server, session, _ = await codex_session(monkeypatch, tmp_path, folder, Reply(True))
    put = []
    monkeypatch.setattr(session._events, 'put', put.append)
    session.on_notification('item/completed', {'threadId': THREAD, 'turnId': TURN, 'item': item})
    assert put == ([step] if step else [])
    await server.close()


def test_the_folder_note_says_whose_words_come_with_a_denial():
	# Without this, Claude took them for the tool's output and asked the owner to repeat them.
	note = files_note(FileAccess("/x", "read-only"))
	assert "the person you're talking to" in note
	assert "a call they decline" in note
