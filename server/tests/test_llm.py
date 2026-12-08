import asyncio

import httpx
import pytest
from openai import AsyncOpenAI

from bt.llm import router

LOCAL_OK = {
    'id': 'x', 'object': 'chat.completion', 'created': 0, 'model': 'm',
    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'Local answer'}, 'finish_reason': 'stop'}],
}


def _client(body, status=200):
    transport = httpx.MockTransport(lambda request: httpx.Response(status, json=body))
    return AsyncOpenAI(base_url='http://test/v1', api_key='k', max_retries=0, http_client=httpx.AsyncClient(transport=transport))


def _install(monkeypatch, body, status=200):
    monkeypatch.setattr(router, '_PROVIDERS', {'ollama': router.Provider('ollama', 'local', _client(body, status))})


@pytest.mark.parametrize('body', [
    {},
    {'choices': []},
    {'choices': [{'index': 0, 'message': {'role': 'assistant'}}]},
    {'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': ['bad']}}]},
])
def test_malformed_local_reply_is_an_error(body, monkeypatch):
    _install(monkeypatch, body)
    with pytest.raises(Exception):
        asyncio.run(router.respond([{'role': 'user', 'content': 'hello'}], 'hello'))


def test_local_answer_reports_ollama(monkeypatch):
    _install(monkeypatch, LOCAL_OK)
    result = asyncio.run(router.respond([], 'hello'))
    assert (result.text, result.compute) == ('Local answer', 'ollama')
