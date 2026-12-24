"""Temporary chat's limits: which CLIs may run one, and the folder each turn works in.

The app keeps the conversation, in memory only, and sends all of it with each turn. Every turn gets a CLI of its own
that saves no session, in a folder that goes when the turn ends.
"""

from __future__ import annotations

import logging
import shutil
import tempfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from bt.config import get_config

log = logging.getLogger("bt.companion")

# Versions that passed scripts/audit_temporary_chat.py; docs/research/mac-11/temporary-chat-audit.md has the results.
# Never add one that hasn't.
TESTED: dict[str, frozenset[str]] = {"claude": frozenset({"2.1.352", "2.1.358"})}
_NAMES = {"claude": "Claude", "codex": "Codex"}


def problem(provider: str, version: str | None) -> str | None:
	"""Why this provider can't run a temporary chat, in words for the owner. None when it can."""
	name, tested = _NAMES[provider], TESTED.get(provider)
	if not tested:
		return f"{name} isn't available for temporary chats. BT hasn't confirmed that it keeps nothing on this Mac."
	if version not in tested:
		return (
			f"{name} {version or '(unknown version)'} isn't available for temporary chats. "
			f"BT has only checked version {', '.join(sorted(tested))}."
		)
	return None


# TMPDIR, because Time Machine leaves it out and macOS empties it. The same path as in TemporaryChat.swift.
def parent() -> Path:
	return Path(tempfile.gettempdir()) / f"bt-temporary-{get_config().profile}"


def sweep() -> None:
	"""Remove what earlier turns left. Only while no turn is running."""
	_remove(parent())


def _remove(folder: Path) -> None:
	try:
		shutil.rmtree(folder)
	except FileNotFoundError:
		pass
	except OSError as error:
		# The app tries again when it next starts.
		log.error("temporary files not removed error_type=%s", type(error).__name__)


@asynccontextmanager
async def private_folder() -> AsyncIterator[Path]:
	parent().mkdir(mode=0o700, parents=True, exist_ok=True)
	folder = Path(tempfile.mkdtemp(dir=parent()))
	try:
		yield folder
	finally:
		_remove(folder)
