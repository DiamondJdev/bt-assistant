# Entry point. Serve FastAPI, Voice activation (wake word, push-to-talk)

from __future__ import annotations
import os
from pathlib import Path

from dotenv import load_dotenv
# bt-dev names its own file here, so it never reads the production .env.
load_dotenv(os.environ.get("BT_ENV_FILE") or Path(__file__).resolve().parent.parent / ".env", override=False)

import logging

import uvicorn
from bt.config import CONFIG
from bt.gateway.direct import MAX_FRAME_BYTES
from bt.gateway.gateway import app

def run(port: int | None = None) -> None:
	logging.basicConfig(
		level=logging.INFO,
		format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
		datefmt="%H:%M:%S",
	)
	uvicorn.run(app, host=CONFIG.host, port=port or CONFIG.port, timeout_graceful_shutdown=30, ws_max_size=MAX_FRAME_BYTES)

if __name__ == "__main__":
	run()
