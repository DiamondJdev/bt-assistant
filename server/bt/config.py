"""
Central configuration, sourced from environment variables so the nixos
systemd unit and local dev both work without code changes.

Config is built lazily, on first access of `CONFIG` (or a call to
`get_config()`), rather than when this module is imported. That lets an
entry point load a .env file into os.environ before any value here is
actually read.
"""

from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass, field


def _env_flag(name: str) -> bool:
	return os.environ.get(name, "") == "1"


_API_KEY_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY")
MIN_MCP_TOKEN_CHARS = 32


def refuse_api_keys() -> None:
	for name in _API_KEY_VARS:
		if os.environ.get(name, "").strip():
			raise ValueError(f"{name} is set; BT runs on subscriptions only, so unset it")


# Tailscale's IPv4 (CGNAT) and IPv6 ranges.
_TAILNET = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))


def _positive_int(name: str) -> int | None:
	raw = os.environ.get(name, "").strip()
	if not raw:
		return None
	if not raw.isdigit() or int(raw) <= 0:
		raise ValueError(f"{name} must be a positive whole number of tokens, got {raw!r}")
	return int(raw)


# Blank means unset: SQLite takes an empty path as a database to throw away.
def _db_path() -> str:
	return os.environ.get("BT_DB_PATH", "").strip() or "bt.sqlite3"


# Beside the database, so a deploy keeps it in the writable state directory.
def _beside_db(name: str) -> str:
	db = _db_path()
	if db == ":memory:":
		return name
	return os.path.join(os.path.dirname(os.path.abspath(db)), name)


def _claude_cwd() -> str:
	return os.environ.get("BT_CLAUDE_CWD", "").strip() or _beside_db("claude-home")


PROVIDERS = ("claude", "codex")


# The provider for new conversations; each conversation keeps its own choice after that.
def _provider() -> str:
	raw = os.environ.get("BT_PROVIDER", "").strip() or "claude"
	if raw not in PROVIDERS:
		raise ValueError(f"BT_PROVIDER must be one of {', '.join(PROVIDERS)}, got {raw!r}")
	return raw


def _port() -> int:
	raw = os.environ.get("BT_PORT", "").strip() or "8080"
	if not raw.isdigit() or not 0 < int(raw) < 65536:
		raise ValueError(f"BT_PORT must be a port number, got {raw!r}")
	return int(raw)


def _private_bind(host: str) -> bool:
	if host == "localhost":
		return True
	try:
		address = ipaddress.ip_address(host)
	except ValueError:
		return False
	return address.is_loopback or any(address in net for net in _TAILNET)


def _dev_ui_default() -> bool:
	raw = os.environ.get("BT_DEVUI")
	if raw is not None:
		return raw == "1"
	return _env_flag("BT_DEVELOPER_MODE")


@dataclass(frozen=True)
class Config:
	# "1" answers through Ollama (and allows voice); unset answers through Claude.
	local: bool = field(default_factory=lambda: _env_flag("BT_LOCAL"))

	# The Mac's own runtime: no BT tools, no approvals and no shell for Codex, until the app can grant them.
	direct: bool = field(default_factory=lambda: _env_flag("BT_DIRECT"))

	# Which BT this is on its host. The Mac app passes its own profile's ID.
	profile: str = field(default_factory=lambda: os.environ.get("BT_PROFILE", "").strip() or "default")

	# Claude, through the owner's subscription (the `claude` CLI). No API keys.
	claude_bin: str = field(default_factory=lambda: os.environ.get("BT_CLAUDE_BIN", "").strip() or "claude")
	claude_model: str | None = field(default_factory=lambda: os.environ.get("BT_CLAUDE_MODEL", "").strip() or None)
	claude_cwd: str = field(default_factory=_claude_cwd)

	# Which subscription answers text chat when BT_LOCAL is off. Phase 5 makes this per conversation.
	provider: str = field(default_factory=_provider)

	# Codex, through the owner's ChatGPT subscription (`codex app-server`). Its own home keeps ~/.codex out.
	codex_bin: str = field(default_factory=lambda: os.environ.get("BT_CODEX_BIN", "").strip() or "codex")
	codex_model: str | None = field(default_factory=lambda: os.environ.get("BT_CODEX_MODEL", "").strip() or None)
	codex_home: str = field(default_factory=lambda: _beside_db("codex-home"))
	codex_cwd: str = field(default_factory=lambda: _beside_db("codex-work"))

	# Local LLM (Ollama)
	ollama_base_url: str = field(default_factory=lambda: os.environ.get("BT_OLLAMA_URL", "").strip() or "http://127.0.0.1:11434")
	ollama_model: str = field(default_factory=lambda: os.environ.get("BT_OLLAMA_MODEL", "").strip() or "qwen3:8b")
	# ollama_model: str = os.environ.get("BT_OLLAMA_MODEL", "gpt-oss:20b") Heavy Model

	context_limit_provider: str | None = field(default_factory=lambda: os.environ.get("BT_CONTEXT_LIMIT_PROVIDER"))
	context_limit_model: str | None = field(default_factory=lambda: os.environ.get("BT_CONTEXT_LIMIT_MODEL"))
	# Only reported when provider and model match; see docs/DEVELOPMENT.md.
	context_limit: int | None = field(default_factory=lambda: _positive_int("BT_CONTEXT_LIMIT"))

	# TTS (Model Responses)
	piper_voice: str = field(default_factory=lambda: os.environ.get("BT_PIPER_VOICE", "en_US-lessac-medium"))
	piper_binary: str = field(default_factory=lambda: os.environ.get("BT_PIPER_BIN", "piper"))

	# STT (User Inputs)
	whisper_model: str = field(default_factory=lambda: os.environ.get("BT_WHISPER_MODEL", "base.en"))
	whisper_device: str = field(default_factory=lambda: os.environ.get("BT_WHISPER_DEVICE", "auto"))

	host: str = field(default_factory=lambda: os.environ.get("BT_HOST", "127.0.0.1"))
	port: int = field(default_factory=_port)
	# Long-lived bearer token for outside agents on /mcp; unset allows only per-conversation tokens.
	mcp_token: str | None = field(default_factory=lambda: os.environ.get("BT_MCP_TOKEN", "").strip() or None)

	# Operator's name, given to BT as a runtime fact when set.
	operator_name: str | None = field(default_factory=lambda: os.environ.get("BT_OPERATOR_NAME") or None)

	# Storage (SQLite)
	db_path: str = field(default_factory=_db_path)

	# Memory (markdown files). Same CWD-relative convention as db_path above.
	memory_dir: str = field(default_factory=lambda: os.environ.get("BT_MEMORY_DIR", "").strip() or "memory")

	# Imported skills, one folder each, which another device may sync. BT also puts drafts the owner accepted here.
	skills_dir: str = field(default_factory=lambda: os.environ.get("BT_SKILLS_DIR", "").strip() or _beside_db("skills"))

	# Tools. On by default, but the kill switch stays until the local model's
	# tool-calling has been exercised in anger.
	tools_enabled: bool = field(default_factory=lambda: os.environ.get("BT_TOOLS", "1") == "1")

	# Voice pipeline (Pipecat). Off unless explicitly enabled.
	voice_enabled: bool = field(default_factory=lambda: _env_flag("BT_VOICE"))
	whisper_compute_type: str = field(default_factory=lambda: os.environ.get("BT_WHISPER_COMPUTE", "default"))

	# Developer toolings
	developer_mode: bool = field(default_factory=lambda: _env_flag("BT_DEVELOPER_MODE"))
	dev_ui_enabled: bool = field(default_factory=_dev_ui_default)

	def validate_access(self) -> None:
		# BT has no login; the tailnet is the access boundary, so never listen beyond it.
		if not _private_bind(self.host):
			raise ValueError("BT_HOST must be loopback or a Tailscale address")
		if self.mcp_token is not None and len(self.mcp_token) < MIN_MCP_TOKEN_CHARS:
			raise ValueError(f"BT_MCP_TOKEN must be at least {MIN_MCP_TOKEN_CHARS} characters")

	@property
	def active_provider(self) -> str:
		return "ollama" if self.local else self.provider

	@property
	def active_model(self) -> str:
		if self.local:
			return self.ollama_model
		model = self.codex_model if self.provider == "codex" else self.claude_model
		return model or "default"

	# Where a provider's own CLI reaches BT's tools.
	@property
	def mcp_url(self) -> str:
		# A wildcard bind is reached on loopback.
		host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(self.host, self.host)
		host = f"[{host}]" if ":" in host else host
		return f"http://{host}:{self.port}/mcp"

	def validate_llm(self) -> None:
		refuse_api_keys()
		if self.voice_enabled and not self.local:
			raise ValueError("Voice runs on Ollama; set BT_LOCAL=1")

	# Ollama serves a native API at /api and an OpenAI-compatible one at /v1.
	# Callers pick the path so BT_OLLAMA_URL stays the only host setting.
	def ollama_url(self, path: str) -> str:
		return f"{self.ollama_base_url.rstrip('/')}/{path.lstrip('/')}"


_config: Config | None = None


def get_config() -> Config:
	global _config
	if _config is None:
		_config = Config()
	return _config


def __getattr__(name: str) -> Config:
	# Keeps `from bt.config import CONFIG` working everywhere without every
	# call site switching to get_config().
	if name == "CONFIG":
		return get_config()
	raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
