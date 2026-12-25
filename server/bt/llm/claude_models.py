"""What each Claude model takes that the CLI doesn't say: images, and whether it sends reasoning summaries.

claude_models.json is the list, by the full name the CLI resolves a model to. A model that isn't on it still gets
text. The server sends its copy to the Mac app, which saves it for the Mac's runtime, so a new model needs a server
update and no new app. docs/research/mac-11/r5-capabilities.md says how each one was checked.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Annotated

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from bt.config import get_config

if TYPE_CHECKING:
	from bt.llm.capabilities import Model

log = logging.getLogger("bt.llm")

SENT = "claude-models.json"  # the same in DirectTurnCoordinator.swift
Amount = Annotated[int, Field(gt=0)]


# Every field is required, so a misspelled one is refused. One that a newer server adds is ignored.
class _Entry(BaseModel):
	model_config = ConfigDict(strict=True, frozen=True)


class Images(_Entry):
	bytes: Amount  # the largest file: 10 MB once encoded, Anthropic's most
	tokens: Amount  # the most one image can cost


class Support(_Entry):
	images: Images | None
	summaries: bool


_LIST = TypeAdapter(Annotated[dict[Annotated[str, Field(min_length=1)], Support], Field(min_length=1)])


def parse(text: str) -> dict[str, Support]:
	"""Raises ValueError for anything that isn't a whole, valid list."""
	return _LIST.validate_json(text)


BUILT_IN = Path(__file__).with_suffix(".json").read_text(encoding="utf-8")
parse(BUILT_IN)  # a bad edit stops BT from starting, before it reaches a Mac


def in_use() -> str:
	"""The list as JSON: on the Mac the server's, once the app has saved a usable one, and otherwise the built-in one."""
	if get_config().direct:
		try:
			sent = (Path(get_config().claude_cwd).parent / SENT).read_text(encoding="utf-8")
			parse(sent)
			return sent
		except FileNotFoundError:
			pass
		except (OSError, ValueError) as error:
			log.warning("the server's model list was not used error_type=%s", type(error).__name__)
	return BUILT_IN


def applied(models: Iterable[Model]) -> tuple[Model, ...]:
	"""The CLI's models, with what the list says about each."""
	known = parse(in_use())
	return tuple(_with(m, known[m.native]) if m.native in known else m for m in models)


def _with(model: Model, support: Support) -> Model:
	model = replace(model, summaries=support.summaries)
	if images := support.images:
		return replace(model, input_types=("text", "image"), file_limits={"image": images.bytes}, image_tokens=images.tokens)
	return model
