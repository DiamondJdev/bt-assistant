import asyncio
import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from bt import approvals, config
from bt.gateway import gateway
from bt.library import get_memory
from bt.llm import turns
from bt.llm.provider import Conversation, TurnIO
from bt.llm.tokens import TOKENS
from bt.tools.registry import default_context, openai_tools
from bt.transcript import actions
from bt.transcript.store import TranscriptStore

AGENT = 'a' * 40
HEADERS = {'Accept': 'application/json, text/event-stream', 'Content-Type': 'application/json'}


@pytest.fixture
def db(monkeypatch):
    store = TranscriptStore(':memory:')
    monkeypatch.setattr(gateway, 'store', store)
    monkeypatch.setattr(approvals.APPROVALS, '_store', store)
    monkeypatch.setattr(config, '_config', replace(config.get_config(), mcp_token=AGENT))
    yield store
    store.close()


@pytest.fixture
def client(db):
    with TestClient(gateway.app, base_url='https://testserver') as c:
        yield c


def rpc(client, token, method, params=None):
    headers = {**HEADERS, **({'Authorization': f'Bearer {token}'} if token else {})}
    body = {'jsonrpc': '2.0', 'id': 1, 'method': method, **({'params': params} if params else {})}
    return client.post('/mcp', json=body, headers=headers, follow_redirects=False)


def tools(client, token):
    return {t['name']: t for t in rpc(client, token, 'tools/list').json()['result']['tools']}


def call(client, token, name, arguments):
    return rpc(client, token, 'tools/call', {'name': name, 'arguments': arguments}).json()['result']


def text(result):
    return result['content'][0]['text']


def test_requests_without_a_token_get_401(client):
    assert rpc(client, None, 'tools/list').status_code == 401
    assert rpc(client, 'nope', 'tools/list').status_code == 401


def test_registry_tools_match_the_openai_rendering(client):
    listed = tools(client, AGENT)
    rendered = {t['function']['name']: t['function'] for t in openai_tools()}
    assert set(listed) == set(rendered)
    for name, tool in listed.items():
        assert tool['inputSchema'] == rendered[name]['parameters'], name
        assert tool['description'] == rendered[name]['description']


def test_conversation_token_runs_memory_write_without_asking(client, db):
    sid = db.new_session()
    token = TOKENS.issue(sid)
    result = call(client, token, 'memory_write', {'name': 'conv-fact', 'description': 'A fact.', 'body': 'Body.'})
    assert text(result).startswith('Saved as conv-fact')
    assert get_memory().read('conv-fact') is not None
    assert approvals.APPROVALS.pending() == []


def test_agent_memory_write_is_queued_for_approval(client, db):
    result = call(client, AGENT, 'memory_write', {'name': 'agent-fact', 'description': 'A fact.', 'body': 'Body.'})
    assert 'Queued' in text(result)
    assert get_memory().read('agent-fact') is None
    [row] = approvals.APPROVALS.pending()
    assert (row.provider, row.conversation_id, row.kind) == ('mcp', None, 'memory_write')
    assert actions.get(db, row.id).arguments['name'] == 'agent-fact'


def test_an_agent_call_that_could_only_fail_is_not_queued(client, db):
    result = call(client, AGENT, 'memory_write', {'name': 'agent-fact', 'description': 'A fact.'})
    assert result['isError'] is True and text(result) == 'memory_write requires body.'
    assert approvals.APPROVALS.pending() == []


def test_agent_reads_run_without_asking(client, db):
    assert 'memory_search' in tools(client, AGENT)
    assert call(client, AGENT, 'memory_search', {'query': 'nothing'})['isError'] is False
    assert approvals.APPROVALS.pending() == []


def test_accepted_queued_write_runs_with_the_saved_arguments(db):
    async def go():
        queue = approvals.Approvals(db)
        row = await queue.queue('mcp', 'memory_write', 's', {'name': 'later-fact', 'description': 'D.', 'body': 'B.'})
        queue.answer(row.id, 'accept', None)
        await queue.actions.idle()

    asyncio.run(go())
    assert get_memory().read('later-fact') is not None


def test_client_tool_relays_to_the_live_turn(client, db, monkeypatch):
    sid = db.new_session()
    seen = []

    async def call_client(call_id, name, raw):
        seen.append((name, json.loads(raw)))
        return '2 events'

    declared = {'type': 'function', 'function': {'name': 'calendar_list', 'description': 'List events.',
                                                  'parameters': {'type': 'object', 'properties': {'day': {'type': 'string'}}}}}
    conv = Conversation(sid, default_context(sid, 'text'), (declared,))
    monkeypatch.setitem(turns.LIVE, sid, (conv, TurnIO(call_client)))
    token = TOKENS.issue(sid)
    assert 'calendar_list' in tools(client, token)
    assert text(call(client, token, 'calendar_list', {'day': 'today'})) == '2 events'
    assert seen == [('calendar_list', {'day': 'today'})]


def test_a_tool_that_could_not_run_is_an_error(client, db):
    result = call(client, TOKENS.issue(db.new_session()), 'memory_search', {})
    assert result['isError'] is True and text(result).startswith('memory_search requires')


def test_agent_token_sees_no_client_tools(client, db, monkeypatch):
    sid = db.new_session()
    declared = {'type': 'function', 'function': {'name': 'calendar_list', 'description': '', 'parameters': {}}}
    monkeypatch.setitem(turns.LIVE, sid, (Conversation(sid, default_context(sid, 'text'), (declared,)), TurnIO()))
    assert 'calendar_list' not in tools(client, AGENT)
    result = call(client, AGENT, 'calendar_list', {})
    assert result['isError'] is True
    assert 'No tool named calendar_list' in text(result)


def test_unknown_and_revoked_tokens_are_rejected(client, db):
    sid = db.new_session()
    token = TOKENS.issue(sid)
    assert TOKENS.issue(sid) == token
    assert rpc(client, token, 'tools/list').status_code == 200
    TOKENS.revoke(sid)
    assert rpc(client, token, 'tools/list').status_code == 401


def test_without_an_agent_token_setting_only_conversation_tokens_work(client, db, monkeypatch):
    monkeypatch.setattr(config, '_config', replace(config.get_config(), mcp_token=None))
    assert rpc(client, AGENT, 'tools/list').status_code == 401
    assert rpc(client, '', 'tools/list').status_code == 401


def test_queued_summary_keeps_identifying_fields_and_hides_the_id(client, db):
    result = call(client, AGENT, 'memory_write', {'body': 'x' * 2000, 'description': 'D.', 'name': 'keep-visible'})
    [row] = approvals.APPROVALS.pending()
    assert 'name=keep-visible' in row.summary
    assert len(row.summary) <= 500
    # The agent must not learn an id it could answer itself.
    assert row.id not in text(result)


def test_agent_catalog_has_no_conversation_reader(client):
    assert 'bt_conversation_read' not in tools(client, AGENT)


def test_conversation_catalog_reads_only_its_own_conversation(client, db, monkeypatch):
    from bt.transcript import store as store_mod
    monkeypatch.setattr(store_mod, '_STORE', db)
    mine, other = db.new_session(), db.new_session()
    db.add_turn(mine, 'user', 'mine says hello')
    db.add_turn(other, 'user', 'other secret')
    token = TOKENS.issue(mine)
    assert 'bt_conversation_read' in tools(client, token)
    result = text(call(client, token, 'bt_conversation_read', {'at': 1, 'count': 50}))
    assert 'mine says hello' in result and 'other secret' not in result
