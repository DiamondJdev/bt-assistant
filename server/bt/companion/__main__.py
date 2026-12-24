"""The Mac app's Python runtime.

`python -I -m bt.companion --serve` answers the app over stdin and stdout (see wire.py).
`python -I -m bt.companion --probe` prints one ready frame when both providers can load.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from contextlib import suppress
from pathlib import Path

from bt.companion import temporary, wire
from bt.companion.profiles import profile_env
from bt.config import get_config


def load_providers() -> None:
	# Imported here so a package missing from the bundle stops the ready frame.
	import bt.companion.tools  # noqa: F401
	import bt.llm.claude  # noqa: F401
	import bt.llm.codex  # noqa: F401


# Applied to this process, because the Agent SDK passes its own environment on to `claude`.
# The app starts the companion in the profile's folder.
def use_profile() -> None:
	env = profile_env(Path.cwd(), "claude") | profile_env(Path.cwd(), "codex")
	os.environ.clear()
	os.environ.update(env)


async def _close_providers() -> None:
	from bt.llm.codex_rpc import APP_SERVER, FILES_SERVER

	with suppress(TimeoutError):
		await asyncio.wait_for(asyncio.gather(APP_SERVER.close(), FILES_SERVER.close()), wire.SHUTDOWN_SECONDS / 2)


def probe() -> None:
	print(json.dumps({"v": wire.VERSION, "type": "ready"}), flush=True)


async def _serve_stdio() -> None:
	# Only frames may reach the app, so anything else that prints goes to stderr.
	frames = os.fdopen(os.dup(1), "wb", buffering=0)
	os.dup2(2, 1)
	loop = asyncio.get_running_loop()
	reader = asyncio.StreamReader(limit=wire.MAX_LINE_BYTES)
	await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
	transport, protocol = await loop.connect_write_pipe(asyncio.streams.FlowControlMixin, frames)
	transport.set_write_buffer_limits(0)  # drain() then means written
	await wire.serve(reader, asyncio.StreamWriter(transport, protocol, None, loop))
	await _close_providers()
	temporary.sweep()  # a turn cut off by the exit had no time to clean up
	# asyncio.run would wait forever for a turn that ignores cancellation.
	os._exit(0)


def main() -> int:
	parser = argparse.ArgumentParser(prog="bt.companion")
	mode = parser.add_mutually_exclusive_group(required=True)
	mode.add_argument("--probe", action="store_true", help="check that the runtime can load, then exit")
	mode.add_argument("--serve", action="store_true", help="answer the Mac app over stdin and stdout")
	args = parser.parse_args()
	if args.serve and os.getpgrp() != os.getpid():
		os.setpgrp()  # the app stops this group, so a provider's process never outlives the companion
	try:
		if args.serve:
			use_profile()
		get_config().validate_llm()
		load_providers()
	except (ImportError, ValueError) as error:
		print(f"bt.companion: {error}", file=sys.stderr)
		return 1
	if args.serve:
		asyncio.run(_serve_stdio())
	else:
		probe()
	return 0


if __name__ == "__main__":
	sys.exit(main())
