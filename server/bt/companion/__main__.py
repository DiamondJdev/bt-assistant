"""`python -I -m bt.companion --probe` prints one ready frame when both providers can load."""

from __future__ import annotations

import argparse
import json
import sys

from bt.config import get_config

WIRE_VERSION = 1


def probe() -> None:
	# Imported here so a package missing from the bundle stops the ready frame.
	import bt.llm.claude  # noqa: F401
	import bt.llm.codex  # noqa: F401

	print(json.dumps({"v": WIRE_VERSION, "type": "ready"}), flush=True)


def main() -> int:
	parser = argparse.ArgumentParser(prog="bt.companion")
	parser.add_argument("--probe", action="store_true", required=True, help="check that the runtime can load, then exit")
	parser.parse_args()
	try:
		get_config().validate_llm()
		probe()
	except (ImportError, ValueError) as error:
		print(f"bt.companion: {error}", file=sys.stderr)
		return 1
	return 0


if __name__ == "__main__":
	sys.exit(main())
