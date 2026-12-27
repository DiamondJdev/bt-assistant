"""
BT's memories, kept as Markdown files, and what skill_library.py shares with them.
"""

from __future__ import annotations

import difflib
import hashlib
import logging
import os
import re
import tempfile
import threading
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import accumulate
from pathlib import Path
from urllib.parse import quote

from bt.config import CONFIG

log = logging.getLogger("bt.library")

FENCE = "---"
INDEX_NAME = "MEMORY.md"
INDEX_LIMIT = 60
MORE_MEMORIES = "More memories exist. Use memory_search to find them."
MEMORY_TYPES = ("user", "feedback", "project", "reference")


def _utcnow() -> str:
	return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------ frontmatter processing ----------------------------------
def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
	lines = text.splitlines()
	if not lines or lines[0].strip() != FENCE:
		return {}, text

	meta: dict[str, str] = {}
	for index, line in enumerate(lines[1:], start=1):
		if line.strip() == FENCE:
			return meta, "\n".join(lines[index + 1:]).strip()
		key, separator, value = line.partition(":")
		if separator:
			meta[key.strip()] = _unquote(value.strip())
	return {}, text


def render_frontmatter(meta: dict[str, str], body: str) -> str:
	lines = [FENCE]
	lines += [f"{key}: {_quote(value)}" for key, value in meta.items()]
	lines.append(FENCE)
	return "\n".join(lines) + "\n\n" + body.strip() + "\n"


def _unquote(value: str) -> str:
	if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
		return value[1:-1]
	return value

def _quote(value: str) -> str:
	flat = " ".join(value.split())
	return f'"{flat}"' if ":" in flat or flat[:1] in ("'", '"') else flat


# The file has either its old text or all of the new, even after a power cut.
def write_atomic(path: Path, text: str) -> None:
	fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".", suffix=".tmp")
	try:
		with os.fdopen(fd, "w", encoding="utf-8") as file:
			file.write(text)
			file.flush()
			os.fsync(file.fileno())
		os.replace(temporary, path)
	except BaseException:
		with suppress(OSError):
			os.unlink(temporary)
		raise
	_sync_folder(path.parent)


def _sync_folder(folder: Path) -> None:
	fd = os.open(folder, os.O_RDONLY)
	try:
		os.fsync(fd)
	finally:
		os.close(fd)


_SLUG_SEPARATORS = re.compile(r"[^a-z0-9]+")

# Ensure name is usable as a filename
def slugify(name: str) -> str:
	slug = _SLUG_SEPARATORS.sub("-", name.strip().lower()).strip("-")[:60].strip("-")
	if not slug:
		raise ValueError(f"name does not produce a usable filename: {name!r}")
	return slug


# ----------------------------- memory processing ---------------------------------

@dataclass(frozen=True)
class Memory:
	name: str
	description: str
	type: str
	updated: str
	body: str
	id: str = ""  # its file's name without .md, which the name inside may not match
	revision: str = ""  # what the file said when this was read

_WORDS = re.compile(r"[a-z0-9']+")

# Words that match nearly every memory; voice turns are searched automatically, so small talk must miss.
_FILLER = frozenset("""
about all and any are but can could did does doing for from get going got had has have hey how i'm
its it's just know not please remember should some tell than that the them then there they this was
were what when where who why will with would you you're your
""".split())

# The words of a request that say what it's about.
def content_words(text: str) -> list[str]:
	return [w for w in _WORDS.findall(text.lower()) if len(w) > 2 and w not in _FILLER]


SEARCH_BODY_CHARS = 600

# Name matches beat description matches beat body matches.
_WEIGHTS = ((3, "name"), (2, "description"), (1, "body"))

def _score(memory: Memory, words: list[str]) -> int:
	return sum(
		weight * getattr(memory, field).lower().count(word)
		for weight, field in _WEIGHTS
		for word in words
	)

def _fuzzy_score(memory: Memory, words: list[str]) -> int:
	score = 0
	for weight, field in _WEIGHTS:
		haystack = set(_WORDS.findall(getattr(memory, field).lower()))
		for word in words:
			if difflib.get_close_matches(word, haystack, n=1, cutoff=0.6):
				score += weight
	return score

def _new_memory(name: str, description: str, body: str, type: str) -> Memory:
	if type not in MEMORY_TYPES:
		raise ValueError(f"unknown memory type: {type!r}")
	if not description.strip():
		raise ValueError("a memory needs a description")
	return Memory(name, " ".join(description.split()), type, _utcnow(), body.strip())

def _render(memory: Memory) -> str:
	meta = {key: getattr(memory, key) for key in ("name", "description", "type", "updated")}
	return render_frontmatter(meta, memory.body)

# The same file with new words, whatever else its header says.
def _reworded(text: str, description: str, body: str) -> str:
	lines = text.splitlines()
	end = next(n for n, line in enumerate(lines[1:], start=1) if line.strip() == FENCE)
	kept = [line for line in lines[1:end] if line.partition(":")[0].strip() not in ("description", "updated")]
	new = [f"description: {_quote(description)}", f"updated: {_quote(_utcnow())}"]
	return "\n".join([FENCE, *kept, *new, FENCE]) + "\n\n" + body.strip() + "\n"

# From bytes, so a file that isn't valid UTF-8 has a revision too.
def _revision(content: bytes) -> str:
	lines = content.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
	return hashlib.sha256(re.sub(rb"^updated:.*\n", b"", lines, count=1, flags=re.M)).hexdigest()

# A replaced file is a new inode, so two writes within one tick of the clock still differ.
def _signature(path: Path) -> tuple[int, ...]:
	try:
		found = path.stat()
	except FileNotFoundError:  # removed since it was listed
		return ()
	return found.st_mtime_ns, found.st_size, found.st_ino


class MemoryStore:
	def __init__(self, root: str | Path) -> None:
		# Created on first write, so a missing or read-only dir only breaks writes.
		self._root = Path(root).resolve()
		self._cache: tuple[tuple, list[Memory]] = ((), [])
		# Held by whoever changes files, so an edit of the owner's isn't overtaken between its check and its write.
		self.lock = threading.RLock()

	def _path(self, name: str) -> Path:
		path = (self._root / f"{slugify(name)}.md").resolve()
		if path.parent != self._root:
			raise ValueError(f"invalid memory name: {name!r}")
		return path

	def _files(self) -> list[Path]:
		# Not glob(), which finds nothing in a folder it may not read; that must not look like no memories.
		try:
			return sorted(p for p in self._root.iterdir() if p.suffix == ".md" and p.name != INDEX_NAME)
		except FileNotFoundError:
			return []

	def _load(self, path: Path) -> Memory | None:
		try:
			content = path.read_bytes()
			meta, body = parse_frontmatter(content.decode("utf-8"))
		except (OSError, UnicodeDecodeError):
			log.warning("could not read memory %s", path.name)
			return None
		if not meta.get("description"):
			log.warning("memory %s has no description, skipping", path.name)
			return None
		return Memory(
			name=meta.get("name") or path.stem,
			description=meta["description"],
			type=meta.get("type", "user"),
			updated=meta.get("updated", ""),
			body=body,
			id=path.stem,
			revision=_revision(content),
		)

	def _all(self) -> list[Memory]:
		# Re-parse only when a file is added, removed or edited; the prompt reads this every turn.
		files = self._files()
		key = tuple((p.name, *_signature(p)) for p in files)
		if key != self._cache[0]:
			self._cache = (key, [m for m in (self._load(p) for p in files) if m is not None])
		return self._cache[1]

	# By the name search gives, which in a file made by hand needn't be a slug, or the file's.
	def read(self, name: str) -> Memory | None:
		named = [m for m in self._all() if name in (m.id, m.name)]
		if named:
			return next((m for m in named if m.id == name), named[0])
		path = self._path(name)
		return self._load(path) if path.is_file() else None

	def write(self, name: str, description: str, body: str, type: str = "user") -> Memory:
		path = self._path(name)
		memory = _new_memory(path.stem, description, body, type)
		with self.lock:
			self._root.mkdir(parents=True, exist_ok=True)
			write_atomic(path, _render(memory))
			self.write_index()
		return memory

	# The file for an id from index(). It is looked up, never built from what was sent.
	def _listed(self, memory_id: str) -> Path | None:
		return next((p for p in self._files() if p.stem == memory_id), None)

	def find(self, memory_id: str) -> Memory | None:
		path = self._listed(memory_id)
		return self._load(path) if path else None

	# The file as it would be with the owner's words in it.
	def corrected(self, memory: Memory, description: str, body: str) -> str:
		if not description.strip():
			raise ValueError("a memory needs a description")
		path = self._listed(memory.id)
		if path is None:
			raise ValueError("that memory is gone")
		return _reworded(path.read_text(encoding="utf-8"), description, body)

	# The id and file `write` would leave. Refuses whatever `write` would refuse.
	def drafted(self, name: str, description: str, body: str, type: str = "user") -> tuple[str, str]:
		stem = self._path(name).stem
		return stem, _render(_new_memory(stem, description, body, type))

	# Replaces a file that is still at `base` ("absent" for a new one), or removes it when `content` is None.
	# Doing it again is harmless.
	# False if the file has become something else, which then stays.
	def swap(self, memory_id: str, base: str, content: str | None) -> bool:
		with self.lock:
			path = self._listed(memory_id)
			now = _revision(path.read_bytes()) if path else "absent"
			if now != (_revision(content.encode()) if content is not None else "absent"):
				if now != base:
					return False
				if content is None:
					path.unlink()
					_sync_folder(self._root)
				else:
					self._root.mkdir(parents=True, exist_ok=True)
					write_atomic(path or self._path(memory_id), content)
			self.write_index()
			return True

	# What a memory says, whenever it was written. A file cut off halfway has a revision of its own.
	def revision(self, name: str) -> str:
		path = self._path(name)
		return _revision(path.read_bytes()) if path.is_file() else "absent"

	# The revision `write` would leave.
	def expected_revision(self, name: str, description: str, body: str, type: str = "user") -> str:
		return _revision(self.drafted(name, description, body, type)[1].encode())

	def search(self, query: str, limit: int = 5) -> list[Memory]:
		words = content_words(query)
		if not words:
			return []

		candidates = self._all()
		scored = [(s, m) for m in candidates if (s := _score(m, words))]

		if not scored:
			scored = [(s, m) for m in candidates if (s := _fuzzy_score(m, words))]

		scored.sort(key=lambda row: (row[0], row[1].updated), reverse=True)
		return [memory for _, memory in scored[:limit]]

	def index(self) -> list[Memory]:
		order = {name: position for position, name in enumerate(MEMORY_TYPES)}
		return sorted(self._all(), key=lambda m: (order.get(m.type, len(order)), m.name))

	# Whole titles only, however little `max_chars` leaves room for.
	def index_lines(self, limit: int = INDEX_LIMIT, max_chars: int | None = None) -> list[str]:
		entries = self.index()
		lines = [f"{m.name}: {m.description}" for m in entries[:limit]]
		if max_chars is not None:
			ends = accumulate(len(line) + 1 for line in lines)
			lines = lines[:sum(end + len(MORE_MEMORIES) <= max_chars for end in ends)]
		if len(entries) > len(lines):
			lines.append(MORE_MEMORIES)
		return lines

	def write_index(self) -> None:
		lines = [
			"# BT memory index",
			"",
			"Generated from the files in this directory. Edits here are overwritten.",
			"",
		]
		lines += [f"- [{m.name}]({quote(m.id)}.md) — {m.description}" for m in self.index()]
		write_atomic(self._root / INDEX_NAME, "\n".join(lines) + "\n")


# --------------------------- singletons ----------------------------

_MEMORY: MemoryStore | None = None

def get_memory() -> MemoryStore:
	global _MEMORY
	if _MEMORY is None:
		_MEMORY = MemoryStore(CONFIG.memory_dir)
	return _MEMORY


# Bodies are included because the local model rarely chains a second call to memory_read.
def recall(memories: list[Memory]) -> str:
	return " ".join(f"{m.name}: {m.description} {_clip(m.body)}" for m in memories)


def _clip(body: str) -> str:
	# ponytail: fixed cap keeps five matches inside a 4096-token context; raise it with num_ctx
	body = body.strip()
	return body if len(body) <= SEARCH_BODY_CHARS else body[:SEARCH_BODY_CHARS].rstrip() + " (truncated; memory_read has the rest)"
