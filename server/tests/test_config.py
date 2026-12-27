import pytest

from bt.config import Config


@pytest.mark.parametrize('host', ['127.0.0.1', '::1', 'localhost', '100.101.102.103', 'fd7a:115c:a1e0::1'])
def test_loopback_and_tailscale_binds_are_allowed(host):
    Config(host=host).validate_access()


@pytest.mark.parametrize('host', ['0.0.0.0', '::', '192.168.1.20', 'bt.local'])
def test_binds_outside_tailscale_are_refused(host):
    # Access is open, so the tailnet is the only boundary.
    with pytest.raises(ValueError, match='BT_HOST'):
        Config(host=host).validate_access()


@pytest.mark.parametrize('raw', ['8k', '0', '-1'])
def test_bad_context_limit_names_the_setting(monkeypatch, raw):
    from bt.config import Config
    monkeypatch.setenv('BT_CONTEXT_LIMIT', raw)
    with pytest.raises(ValueError, match='BT_CONTEXT_LIMIT'):
        Config()


def test_context_limit_is_optional(monkeypatch):
    from bt.config import Config
    monkeypatch.delenv('BT_CONTEXT_LIMIT', raising=False)
    assert Config().context_limit is None
    monkeypatch.setenv('BT_CONTEXT_LIMIT', '8192')
    assert Config().context_limit == 8192


@pytest.mark.parametrize('var', ['ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'OPENAI_API_KEY'])
def test_api_keys_in_the_environment_stop_startup(monkeypatch, var):
    monkeypatch.setenv(var, 'sk-test')
    with pytest.raises(ValueError, match=var):
        Config().validate_llm()


def test_blank_api_keys_are_ignored(monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', '  ')
    Config().validate_llm()


def test_voice_requires_local(monkeypatch):
    monkeypatch.setenv('BT_VOICE', '1')
    monkeypatch.delenv('BT_LOCAL', raising=False)
    with pytest.raises(ValueError, match='BT_LOCAL=1'):
        Config().validate_llm()


def test_active_provider_follows_bt_local(monkeypatch):
    monkeypatch.delenv('BT_LOCAL', raising=False)
    assert Config().active_provider == 'claude'
    monkeypatch.setenv('BT_LOCAL', '1')
    assert Config().active_provider == 'ollama'


def test_claude_settings_have_defaults(monkeypatch):
    for name in ('BT_CLAUDE_BIN', 'BT_CLAUDE_MODEL', 'BT_CLAUDE_CWD'):
        monkeypatch.delenv(name, raising=False)
    cfg = Config()
    assert (cfg.claude_bin, cfg.claude_model, cfg.claude_cwd) == ('claude', None, 'claude-home')


def test_claude_cwd_defaults_next_to_the_database(monkeypatch, tmp_path):
    import os
    monkeypatch.delenv('BT_CLAUDE_CWD', raising=False)
    monkeypatch.setenv('BT_DB_PATH', str(tmp_path / 'bt.sqlite3'))
    assert Config().claude_cwd == os.path.join(str(tmp_path), 'claude-home')
    monkeypatch.setenv('BT_DB_PATH', ':memory:')
    assert Config().claude_cwd == 'claude-home'


def test_explicit_claude_cwd_wins(monkeypatch, tmp_path):
    monkeypatch.setenv('BT_DB_PATH', str(tmp_path / 'bt.sqlite3'))
    monkeypatch.setenv('BT_CLAUDE_CWD', '/srv/claude')
    assert Config().claude_cwd == '/srv/claude'


def test_short_mcp_token_is_refused(monkeypatch):
    monkeypatch.setenv('BT_MCP_TOKEN', 'short')
    with pytest.raises(ValueError, match='BT_MCP_TOKEN'):
        Config().validate_access()
    monkeypatch.setenv('BT_MCP_TOKEN', 'x' * 32)
    Config().validate_access()
    monkeypatch.delenv('BT_MCP_TOKEN')
    assert Config().mcp_token is None
    Config().validate_access()


def test_provider_setting(monkeypatch):
    monkeypatch.delenv('BT_LOCAL', raising=False)
    monkeypatch.setenv('BT_PROVIDER', 'codex')
    assert Config().provider == 'codex'
    assert Config().active_provider == 'codex'
    monkeypatch.setenv('BT_LOCAL', '1')
    assert Config().active_provider == 'ollama'
    monkeypatch.setenv('BT_PROVIDER', 'gpt')
    with pytest.raises(ValueError, match='BT_PROVIDER'):
        Config()


def test_provider_defaults_to_claude(monkeypatch):
    monkeypatch.delenv('BT_PROVIDER', raising=False)
    assert Config().provider == 'claude'


def test_mcp_url_uses_host_and_port(monkeypatch):
    monkeypatch.setenv('BT_PORT', '8081')
    assert Config(host='127.0.0.1').mcp_url == 'http://127.0.0.1:8081/mcp'
    assert Config(host='::1').mcp_url == 'http://[::1]:8081/mcp'


def test_mcp_url_reaches_a_wildcard_bind_on_loopback(monkeypatch):
    monkeypatch.setenv('BT_PORT', '8081')
    assert Config(host='0.0.0.0').mcp_url == 'http://127.0.0.1:8081/mcp'
    assert Config(host='::').mcp_url == 'http://[::1]:8081/mcp'


def test_codex_paths_sit_beside_the_database(monkeypatch, tmp_path):
    monkeypatch.setenv('BT_DB_PATH', str(tmp_path / 'bt.sqlite3'))
    config = Config()
    assert config.codex_home == str(tmp_path / 'codex-home')
    assert config.codex_cwd == str(tmp_path / 'codex-work')
    assert config.codex_bin  # conftest points it at the blocked stub


@pytest.mark.parametrize('blank', ['', '  '])
def test_blank_paths_and_ollama_settings_mean_the_default(monkeypatch, blank):
    import os
    names = ('BT_DB_PATH', 'BT_MEMORY_DIR', 'BT_OLLAMA_URL', 'BT_OLLAMA_MODEL')
    for name in names:
        monkeypatch.delenv(name, raising=False)
    usual = Config()
    for name in names:
        monkeypatch.setenv(name, blank)
    assert Config() == usual
    assert usual.db_path == 'bt.sqlite3' and usual.codex_home == os.path.join(os.getcwd(), 'codex-home')
