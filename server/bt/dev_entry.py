# Dev entry point (`bt-dev`).
# Loads shellVar -> .env.dev -> .env in order

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(_ROOT / ".env.dev", override=False)
# Before bt.main reads the config, so /mcp's address matches where dev listens.
os.environ.setdefault("BT_PORT", "8081")

from bt.main import run as _run


def run() -> None:
	_run()


__all__ = ["run"]
