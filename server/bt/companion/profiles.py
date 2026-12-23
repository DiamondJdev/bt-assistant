"""The environment the Mac companion and the provider CLIs it starts run in."""

from __future__ import annotations

import logging
import os
import shutil
import signal
import subprocess
import tempfile
from contextlib import suppress
from functools import lru_cache
from pathlib import Path

from bt.config import PROVIDERS, refuse_api_keys

log = logging.getLogger("bt.companion")

SHELL_SECONDS = 10  # a first login after a restart can take over 5; the app waits 20 for the companion
# Nothing else gets through, so a stray setting can't redirect a CLI or change its account.
KEPT = ("HOME", "USER", "LOGNAME", "SHELL", "TMPDIR", "LANG", "BT_PROFILE")
# Where the CLIs' installers put them, for a login shell that says nothing useful.
USUAL = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin")
_MARK = "__BT_PATH__"


def _merged(path: str) -> str:
	folders = [*path.split(":"), *(os.path.expanduser(folder) for folder in USUAL)]
	return ":".join(dict.fromkeys(folder for folder in folders if os.path.isabs(folder)))


@lru_cache
def login_path(shell: str) -> str:
	"""PATH as the owner's terminal has it. Apps opened from Finder don't get it. Nothing else is read."""
	script = f"echo {_MARK}; /usr/bin/printenv PATH; echo {_MARK}"
	# A file, not a pipe: a program the startup files leave running would hold a pipe open.
	with tempfile.TemporaryFile() as out:
		try:
			# Its own group, so a startup file that hangs is stopped along with whatever it started.
			child = subprocess.Popen(
				[shell, "-lic", script], stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.DEVNULL,
				start_new_session=True,
			)
		except OSError as error:
			log.warning("login shell did not start error_type=%s", type(error).__name__)
			return _merged("")
		try:
			child.wait(SHELL_SECONDS)
		except subprocess.TimeoutExpired:
			with suppress(ProcessLookupError, PermissionError):  # it ended just now
				os.killpg(child.pid, signal.SIGKILL)
			child.wait()
		out.seek(0)
		marked = out.read().decode(errors="replace").split(_MARK)
	if len(marked) != 3:
		log.warning("login shell gave no PATH")
		return _merged("")
	return _merged(marked[1].strip())


def profile_env(root: Path, provider: str) -> dict[str, str]:
	"""The whole environment for one provider in one profile. Raises if an API key is set."""
	refuse_api_keys()
	if provider not in PROVIDERS:
		raise ValueError(f"unknown provider {provider!r}")
	shell = os.environ.get("SHELL", "")
	path = login_path(shell) if shell else _merged(os.environ.get("PATH", ""))
	env = {name: os.environ[name] for name in KEPT if name in os.environ} | {
		"PATH": path,
		f"BT_{provider.upper()}_BIN": shutil.which(provider, path=path) or provider,
		"BT_DIRECT": "1",
		"BT_TOOLS": "0",
		"BT_DB_PATH": str(root / "bt.sqlite3"),  # never opened; it only places the folders beside it
		"BT_MEMORY_DIR": str(root / "memory"),
	}
	# Claude uses the owner's own login. Codex would read its home's instructions and MCP servers too, so BT keeps one.
	return env | ({"CODEX_HOME": str(root / "codex-home")} if provider == "codex" else {})
