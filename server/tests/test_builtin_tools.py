import asyncio
from types import SimpleNamespace

from bt.library import SEARCH_BODY_CHARS, MemoryStore
from bt.tools import builtin


def test_memory_search_returns_full_text(tmp_path):
    # The local model will not chain a second call to memory_read, so search must carry the body.
    store = MemoryStore(tmp_path)
    store.write('to-do-list', 'To-do list', '1. Fix dinner\n2. Do chemistry homework')
    result = asyncio.run(builtin.memory_search(SimpleNamespace(memory=store), 'to-do list'))
    assert 'Do chemistry homework' in result


def test_memory_search_caps_long_bodies(tmp_path):
    store = MemoryStore(tmp_path)
    store.write('notes', 'Notes', 'word ' * 2000)
    result = asyncio.run(builtin.memory_search(SimpleNamespace(memory=store), 'notes'))
    assert len(result) < 2 * SEARCH_BODY_CHARS


def test_environment_report_skips_ollama_when_not_local(monkeypatch):
    from dataclasses import replace
    async def no_probe():
        raise AssertionError('claude mode must not probe Ollama')
    monkeypatch.setattr(builtin, '_ollama_reachable', no_probe)
    monkeypatch.setattr(builtin, 'CONFIG', replace(builtin.CONFIG, local=False))
    report = asyncio.run(builtin.environment_report(SimpleNamespace()))
    assert 'local model' not in report
    assert "BT runs on the owner's Claude and ChatGPT subscriptions." in report  # a chat may be on either
