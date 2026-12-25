"""Skills: folders with a SKILL.md, packaged with BT or synced into BT_SKILLS_DIR.

Imported skills are text from outside. They are read again each time, so a synced change needs no restart, and
nothing in one is run, followed out of its folder or taken as a permission.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import uuid
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path

from bt.config import CONFIG
from bt.library import FENCE, content_words, parse_frontmatter, render_frontmatter, write_atomic

PACKAGED = Path(__file__).parent / "skills" / "library"
SURFACES = ("text", "voice")
MAX_BYTES = 100_000
MAX_NAME = 64
MAX_DESCRIPTION = 1024
MAX_DRAFT = 20_000  # the owner reads all of it in Inbox
MAX_LISTED = 20  # files named when BT asks to delete a skill
FITTING_LIMIT = 3
LINE_CHARS = 300
_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_BLOCK = re.compile(r"[>|][+-]?\s+")  # YAML's marks for text that continues on the next lines


class SkillError(ValueError):
	"""What is wrong with a skill, written for the owner."""


@dataclass(frozen=True)
class Skill:
	name: str
	description: str
	surfaces: frozenset[str]
	body: str
	folder: Path
	imported: bool
	has_scripts: bool

	@property
	def line(self) -> str:
		return f"{self.name}: {self.description[:LINE_CHARS]}"

	# Said before an imported skill's own words.
	@property
	def limits(self) -> str:
		if not self.imported:
			return ""
		scripts = " Its scripts can't run in BT, so say so if a step needs one." if self.has_scripts else ""
		return f"An imported skill, {self.name}. It adds no tools or permissions.{scripts}"


@dataclass(frozen=True)
class SkillProblem:
	folder: str
	reason: str


@dataclass(frozen=True)
class SkillScan:
	skills: tuple[Skill, ...]
	problems: tuple[SkillProblem, ...]


# Never follows a link and never waits on a pipe.
def _read(path: Path) -> str:
	try:
		fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
	except FileNotFoundError:
		raise SkillError(f"It has no {path.name}.") from None
	except OSError as exc:
		raise SkillError(f"BT can't read its {path.name}.") from exc
	with os.fdopen(fd, "rb") as file:
		if not stat.S_ISREG(os.fstat(fd).st_mode):
			raise SkillError(f"BT can't read its {path.name}, which isn't a file.")
		content = file.read(MAX_BYTES + 1)
	if len(content) > MAX_BYTES:
		raise SkillError(f"Its {path.name} is over {MAX_BYTES // 1000} KB.")
	try:
		return content.decode("utf-8")
	except UnicodeDecodeError:
		raise SkillError(f"Its {path.name} isn't plain text.") from None


def _raise(error: OSError) -> None:
	raise error


# Every file and link under a folder, sorted. Doesn't follow links.
def _inside(folder: Path) -> list[Path]:
	found: list[Path] = []
	for top, folders, files in os.walk(folder, onerror=_raise):
		found += [Path(top, name) for name in files if name != ".DS_Store"]
		found += [Path(top, name) for name in folders if os.path.islink(os.path.join(top, name))]
	return sorted(found)


def _fingerprint(path: Path) -> bytes:
	mode = path.lstat().st_mode
	if stat.S_ISLNK(mode):
		return hashlib.sha256(b"link" + os.fsencode(os.readlink(path))).digest()
	if not stat.S_ISREG(mode):
		return hashlib.sha256(b"special").digest()  # a pipe would never end
	with path.open("rb") as file:
		return hashlib.file_digest(file, "sha256").digest()


# The part of YAML that skills use: one value per key, which may continue on indented lines.
def _parse(text: str) -> tuple[dict[str, str], str]:
	lines = text.splitlines()
	end = next((n for n, line in enumerate(lines[1:], start=1) if line.strip() == FENCE), None)
	if end is None or lines[0].strip() != FENCE:
		raise SkillError("Its SKILL.md doesn't start with a name and description between --- lines.")
	fields: list[list[str]] = []
	for line in lines[1:end]:
		if line[:1].isspace() and fields:
			fields[-1].append(line.strip())
		elif line.strip():
			fields.append([line.strip()])
	joined = [" ".join(part for part in field if part) for field in fields]
	meta, _ = parse_frontmatter("\n".join([FENCE, *joined, FENCE]))
	return {key: _BLOCK.sub("", value, count=1) if _BLOCK.match(value) else value for key, value in meta.items()}, "\n".join(lines[end + 1:]).strip()


def _check(name: str, description: str) -> None:
	if len(name) > MAX_NAME or not _NAME.fullmatch(name):
		raise SkillError(f"A skill's name must be lowercase letters, numbers and hyphens, at most {MAX_NAME} characters.")
	if not description:
		raise SkillError("It has no description, so BT can't tell when to use it.")
	if len(description) > MAX_DESCRIPTION:
		raise SkillError(f"Its description is over {MAX_DESCRIPTION} characters.")


def _load(folder: Path, imported: bool) -> Skill:
	if folder.is_symlink():
		raise SkillError("It's a link. Put the folder itself here.")
	meta, body = _parse(_read(folder / "SKILL.md"))
	description = " ".join(meta.get("description", "").split())
	_check(folder.name, description)
	surfaces = frozenset(s.strip() for s in meta.get("surfaces", ", ".join(SURFACES)).split(",")) & set(SURFACES)
	if not surfaces:
		raise SkillError("Its surfaces must be text, voice or both.")
	return Skill(folder.name, description, surfaces, body, folder, imported, os.path.lexists(folder / "scripts"))


class SkillLibrary:
	def __init__(self, root: str | Path) -> None:
		self.root = Path(root).resolve()

	# ponytail: reads every skill each time; keep them by file time if a library grows past a few hundred.
	def scan(self) -> SkillScan:
		packaged, broken = self._scan(PACKAGED, imported=False)
		imported, problems = self._scan(self.root, imported=True)
		return SkillScan((*packaged, *imported), (*broken, *problems))

	def _scan(self, root: Path, *, imported: bool) -> tuple[list[Skill], list[SkillProblem]]:
		skills: list[Skill] = []
		problems: list[SkillProblem] = []
		try:
			# Hidden folders are Syncthing's.
			folders = sorted(p for p in root.iterdir() if not p.name.startswith(".") and (p.is_dir() or p.is_symlink()))
		except FileNotFoundError:
			return skills, problems
		except OSError:
			return skills, [SkillProblem(root.name, "BT can't read the skills folder.")]
		for folder in folders:
			try:
				if imported and self._is_packaged(folder.name):
					raise SkillError("BT already has a skill with this name.")
				skills.append(_load(folder, imported))
			except SkillError as exc:
				problems.append(SkillProblem(folder.name, str(exc)))
			except OSError:
				problems.append(SkillProblem(folder.name, "BT can't read this folder."))
		return skills, problems

	@staticmethod
	def _is_packaged(name: str) -> bool:
		return (PACKAGED / name).is_dir()

	# Looked up among the skills found, so a name is never made into a path.
	def get(self, name: str) -> Skill | None:
		return next((s for s in self.scan().skills if s.name == name), None)

	# The skills whose name or description shares the most words with a request.
	def fitting(self, text: str, surface: str) -> tuple[Skill, ...]:
		words = set(content_words(text))
		if not words:
			return ()
		scored = [(len(words.intersection(content_words(f"{s.name} {s.description}"))), s) for s in self.scan().skills if surface in s.surfaces]
		best = sorted((row for row in scored if row[0]), key=lambda row: -row[0])
		return tuple(skill for _, skill in best[:FITTING_LIMIT])

	def read_file(self, skill: Skill, file: str) -> str:
		"""A supporting text file inside the skill's own folder. Raises SkillError if BT won't open it."""
		refused = SkillError(f"BT can't open {file!r}. Only text files inside the skill's folder can be read, and none of its scripts.")
		try:
			folder = skill.folder.resolve(strict=True)
			target = (folder / file).resolve(strict=True)
			inside = target.relative_to(folder)
			if inside.parts and inside.parts[0].lower() != "scripts":
				return _read(target)
		except SkillError:
			raise  # it says what is wrong with the file
		except (OSError, ValueError) as exc:
			raise refused from exc
		raise refused

	def is_reached_by(self, command: str, cwd: str) -> bool:
		"""Whether a shell command names this folder or runs in it. A guard against scripts, not a sandbox."""
		words = re.findall(r"[^\s'\"=;|&()<>`]+", command)
		places = [Path(os.path.realpath(os.path.join(cwd or os.sep, word))) for word in (".", *words)]
		# By name too: after a `cd`, or with ~ or a variable, where a relative path leads isn't known.
		parts = {part for word in words for part in word.lower().split("/") if part.strip("*")}
		return any(place.is_relative_to(self.root) for place in places) or any(fnmatch(self.root.name.lower(), part) for part in parts)

	# -- drafts --

	def revision(self, name: str) -> str:
		try:
			return hashlib.sha256(_read(self.root / name / "SKILL.md").encode()).hexdigest()
		except SkillError:
			return "absent" if not os.path.lexists(self.root / name / "SKILL.md") else "unreadable"

	def render(self, name: str, description: str, body: str, surfaces: str = "") -> str:
		"""The SKILL.md a draft would become. Raises SkillError if it can't be one."""
		if not all(isinstance(part, str) for part in (name, description, body)):
			raise SkillError("A skill's name, description and body must be text.")
		description = " ".join(description.split())
		_check(name, description)
		if self._is_packaged(name):
			raise SkillError("BT already has a built-in skill with this name.")
		if not body.strip() or len(body) > MAX_DRAFT:
			raise SkillError(f"A skill's instructions must be 1 to {MAX_DRAFT} characters.")
		meta = {"name": name, "description": description} | ({"surfaces": surfaces} if surfaces else {})
		return render_frontmatter(meta, body)

	def install(self, name: str, description: str, body: str, surfaces: str = "") -> None:
		content = self.render(name, description, body, surfaces)
		folder = self.root / name
		if folder.is_symlink():
			raise SkillError("That skill's folder is a link, so BT won't write to it.")
		folder.mkdir(parents=True, exist_ok=True)
		write_atomic(folder / "SKILL.md", content)

	# -- deletions --

	# Looked up among the folders there, so a name is never made into a path. A broken skill counts too.
	def _own(self, name: str) -> Path | None:
		try:
			return next((p for p in self.root.iterdir() if p.name == name and not name.startswith(".")), None)
		except FileNotFoundError:
			return None

	def contents(self, name: str) -> tuple[str, str]:
		"""A hash of everything in one of the owner's skill folders, and what is in it, one name to a line.

		("absent", "") if there is no such folder. Raises OSError if BT can't read all of it.
		"""
		folder = self._own(name)
		if folder is None:
			return "absent", ""
		digest, names = hashlib.sha256(), []
		for path in _inside(folder):
			relative = str(path.relative_to(folder))
			digest.update(f"{len(os.fsencode(relative))}:".encode() + os.fsencode(relative) + _fingerprint(path))
			names.append(" ".join(relative.encode(errors="replace").decode().split()))
		more = [f"and {len(names) - MAX_LISTED} more"] if len(names) > MAX_LISTED else []
		return digest.hexdigest(), "\n".join(f"- {each}" for each in [*names[:MAX_LISTED], *more])

	def check_removable(self, name: str) -> None:
		if isinstance(name, str) and self._is_packaged(name):
			raise SkillError("That skill is built into BT, so it can't be deleted.")
		folder = self._own(name) if isinstance(name, str) else None
		if folder is None:
			raise SkillError(f"BT doesn't have a skill named {name}.")
		if folder.is_symlink() or not folder.is_dir():
			raise SkillError("That skill isn't a folder of its own, so BT won't delete it.")

	def remove(self, name: str) -> bool:
		"""Take a skill away at once, then delete its files. False if some couldn't be. Raises if nothing happened."""
		self.check_removable(name)
		# Hidden folders aren't skills.
		gone = self.root / f".deleted-{uuid.uuid4()}"
		(self.root / name).rename(gone)
		try:
			shutil.rmtree(gone)
		except OSError:
			return False
		return True


_SKILLS: SkillLibrary | None = None


def get_skills() -> SkillLibrary:
	global _SKILLS
	if _SKILLS is None:
		_SKILLS = SkillLibrary(CONFIG.skills_dir)
	return _SKILLS
