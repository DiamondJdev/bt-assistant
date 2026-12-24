"""How a message's files reach a model: text inside the message, images beside it."""

from __future__ import annotations

import base64
import json
from typing import Any

from bt.llm.provider import TurnInput


def message_text(turn: TurnInput) -> str:
	"""Everything a turn says in words. Each file is named, so the message can refer to it."""
	files = []
	for file in turn.files:
		name = json.dumps(file.name, ensure_ascii=False)  # quoted, so a name can't pass for anything else
		if file.is_image:
			files.append(f"Attached image {name}.")
		else:
			files.append(f"Attached file {name}:\n{file.data.decode(errors='replace')}\nEnd of attached file {name}.")
	return "\n\n".join(p for p in (turn.preamble, turn.text, *files, turn.note) if p)


def image_blocks(turn: TurnInput) -> list[dict[str, Any]]:
	"""A turn's images as the Messages API takes them."""
	return [
		{"type": "image", "source": {
			"type": "base64", "media_type": file.media_type, "data": base64.b64encode(file.data).decode(),
		}}
		for file in turn.files if file.is_image
	]
