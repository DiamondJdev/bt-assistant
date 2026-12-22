# Dev entry point (`bt-dev`).
# Settings come from the shell, then .env.dev, then the isolated defaults below. It never reads .env.

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

_ENV_FILE = Path(__file__).resolve().parent.parent / ".env.dev"


def isolate(env_file: Path = _ENV_FILE) -> None:
	"""Point BT at its own port and state directory. Call before importing bt.main, which reads the config."""
	load_dotenv(env_file, override=False)
	os.environ["BT_ENV_FILE"] = str(env_file)
	# Outside the checkout, which may sit in a synced folder. The Codex home follows the database.
	state = Path.home() / ".bt-dev"
	state.mkdir(mode=0o700, exist_ok=True)
	defaults = {
		"BT_PORT": "8081",  # where BT Dev connects
		"BT_DB_PATH": str(state / "bt.sqlite3"),
		"BT_MEMORY_DIR": str(state / "memory"),
		"BT_CLAUDE_CWD": str(state / "claude-home"),
	}
	for name, value in defaults.items():
		os.environ.setdefault(name, value)


def run() -> None:
	isolate()
	from bt.main import run as serve

	serve()


__all__ = ["isolate", "run"]
