import asyncio
import json
import runpy
from pathlib import Path

import pytest

from bt import config
from bt.llm import capabilities, claude_models
from bt.llm.capabilities import Controls
from bt.llm.claude import model_info as as_listed
from bt.llm.status import ProviderStatus

NEW = {'value': 'new', 'resolvedModel': 'claude-new-1'}
TAKES_ALL = {'images': {'bytes': 1_000, 'tokens': 50}, 'summaries': True}


def model_info(raw):
    return claude_models.applied([as_listed(raw)])[0]


@pytest.fixture
def mac(monkeypatch, tmp_path):
    """Where the app puts the server's list, beside its runtime's other files."""
    monkeypatch.setenv('BT_DIRECT', '1')
    monkeypatch.setenv('BT_DB_PATH', str(tmp_path / 'bt.sqlite3'))
    monkeypatch.delenv('BT_CLAUDE_CWD', raising=False)
    monkeypatch.setattr(config, '_config', None)
    capabilities._LISTED.clear()
    yield tmp_path / 'claude-models.json'
    monkeypatch.setattr(config, '_config', None)
    capabilities._LISTED.clear()


@pytest.mark.parametrize('name', ['claude-opus-5-6', 'claude-sonnet-5-6', 'claude-fable-5-2', 'claude-haiku-5-5'])
def test_the_built_in_list_names_the_models_the_picker_leads_with(name):
    model = model_info({'value': 'x', 'resolvedModel': name})
    assert model.input_types == ('text', 'image') and model.file_limits == {'image': 7_500_000}
    assert model.image_tokens == 4_784 and model.summaries


@pytest.mark.parametrize('bad', [
    'not json', '[]', '{}', '{"": {"images": null, "summaries": true}}', '{"m": {}}', '{"m": {"images": null}}', '{"m": {"images": null, "summaries": 1}}',
    '{"m": {"images": {"bytes": 1}, "summaries": true}}', '{"m": {"images": {"bytes": "1", "tokens": 1}, "summaries": true}}',
    '{"m": {"images": {"bytes": 0, "tokens": 1}, "summaries": true}}', '{"m": {"images": {"bytes": 1, "tokens": -1}, "summaries": true}}',
])
def test_bad_data_is_refused(bad, mac):
    with pytest.raises(ValueError):
        claude_models.parse(bad)
    mac.write_text(bad)
    assert claude_models.in_use() == claude_models.BUILT_IN  # the Mac goes on with its own


def test_the_mac_uses_the_servers_list(mac):
    assert model_info(NEW).input_types is None
    mac.write_text(json.dumps({'claude-new-1': TAKES_ALL | {'from_a_newer_server': 1}}))
    model = model_info(NEW)
    assert (model.file_limits, model.image_tokens, model.summaries) == ({'image': 1_000}, 50, True)
    # It's the whole list, so the server can also take a model off it.
    assert model_info({'value': 'opus', 'resolvedModel': 'claude-opus-5-6'}).input_types is None


def test_a_model_can_have_summaries_without_images(mac):
    mac.write_text(json.dumps({'claude-new-1': {'images': None, 'summaries': True}}))
    model = model_info(NEW)
    assert model.summaries and model.input_types is None and model.file_limits is None and model.image_tokens is None


def test_a_server_never_reads_a_sent_list(mac, monkeypatch):
    mac.write_text(json.dumps({'claude-new-1': TAKES_ALL}))
    monkeypatch.delenv('BT_DIRECT')
    monkeypatch.setattr(config, '_config', None)
    assert claude_models.in_use() == claude_models.BUILT_IN


def test_a_new_list_counts_without_asking_the_cli_again(mac):
    class Provider:
        key, controls, observed, asked = 'claude', Controls(), capabilities.Observed(), 0

        async def models(self):
            self.asked += 1
            assert self.asked == 1  # asking starts the CLI, which can fail
            mac.write_text('{"claude-other-1": {"images": null, "summaries": true}}')  # one that arrives meanwhile
            return [as_listed(NEW)]

    async def check():
        provider, status = Provider(), ProviderStatus('claude', True, '2', True, 'pro', 'ready')
        assert not (await capabilities.models(provider, status))[0].summaries
        mac.write_text(json.dumps({'claude-new-1': TAKES_ALL}))
        assert (await capabilities.models(provider, status))[0].summaries
    asyncio.run(check())


def test_a_broken_built_in_list_stops_the_server_from_starting(tmp_path):
    """It would refuse every Mac that connects, so a bad edit mustn't get past the deploy."""
    copy = tmp_path / 'claude_models.py'
    copy.write_text(Path(claude_models.__file__).read_text())
    copy.with_suffix('.json').write_text('{"claude-new-1": {"images": null}}')
    with pytest.raises(ValueError):
        runpy.run_path(str(copy))
