#!/usr/bin/env python3
"""Show or delete the build output that belongs to this checkout. See "Cleaning up" in docs/DEVELOPMENT.md."""

from __future__ import annotations

import contextlib
import fcntl
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator
from xml.parsers.expat import ExpatError

from dev import LOCK, MODES, DevError, Developer

XCODE_DERIVED_DATA = Path.home() / "Library/Developer/Xcode/DerivedData"
BUILD_TOOLS = {
    "SWBBuildService", "XCBBuildService", "swift-build", "swift-driver", "swift-frontend", "swift-package", "swift-test",
    "xcodebuild", "xctest",
}
# package_companion.py and remove() work in a temporary folder in the cache folder, and leave it there when killed.
STAGING_NAME, STAGING_CONTENTS = re.compile(r"tmp[a-z0-9_]{8}"), {"previous", "python", "runtime"}


@dataclass(frozen=True)
class Artifact:
    path: Path
    marker: str | None = None  # the file that says what the folder is; deleted last, so a later run still knows
    in_checkout: bool = False


@dataclass(frozen=True)
class Process:
    parent: int
    name: str
    text: str = ""  # arguments and environment. Never print it: it can hold secrets.
    cwd: str = ""
    files: tuple[str, ...] = ()


def find(developer: Developer) -> list[Artifact]:
    root, cache = developer.root, developer.cache
    names = ["swift", "bench", *(developer.derived_data(mode).name for mode in MODES), "companion"]
    found = [Artifact(cache / name) for name in names]
    if cache.is_dir():
        found += [Artifact(path) for path in sorted(cache.iterdir()) if is_staging(path)]
    found.append(Artifact(root / "apple/BTKit/.build", in_checkout=True))
    projects = {str(root / "apple/BT.xcodeproj"), str(root / "apple/BTKit")}
    found += [
        Artifact(path.parent, path.name) for path in sorted(XCODE_DERIVED_DATA.glob("*/info.plist")) if workspace(path) in projects
    ]
    return [artifact for artifact in found if os.path.lexists(artifact.path)]


def is_staging(path: Path) -> bool:
    if not STAGING_NAME.fullmatch(path.name) or path.is_symlink() or not path.is_dir():
        return False
    return {child.name for child in path.iterdir()} <= STAGING_CONTENTS


def workspace(plist: Path) -> str | None:
    """The project that Xcode says it built in this folder."""
    try:
        project = plistlib.loads(plist.read_bytes()).get("WorkspacePath")
    except (OSError, ValueError, AttributeError, ExpatError):
        return None
    return project if isinstance(project, str) else None


def ownership_problem(artifact: Artifact, developer: Developer) -> str | None:
    path = artifact.path
    if path.is_symlink() or path.parent.resolve() != path.parent:
        return "it is a link, so it may belong to another checkout"
    if not path.is_dir() or path.stat().st_uid != os.getuid():
        return "it is not a folder that you own"
    # The cache folder's name comes from this checkout's path, so only a readable record can say otherwise.
    if path.parent == developer.cache and workspace(path / "info.plist") not in {None, str(developer.root / "apple/BT.xcodeproj")}:
        return "Xcode built it for another checkout"
    if artifact.in_checkout:
        if artifact.marker and not (path / artifact.marker).is_file():
            return f"it has no {artifact.marker}"
        tracked = subprocess.run(["git", "-C", str(developer.root), "ls-files", "--", str(path)], capture_output=True, text=True)
        if tracked.returncode or tracked.stdout:
            return "it holds tracked files, or git could not say"
    return None


def running_processes() -> dict[int, Process]:
    """Every process with its arguments and environment, and the open files of yours. Empty if macOS didn't answer."""
    def output(*command: str) -> list[str]:
        # In other locales lsof escapes accented letters. Not splitlines(), which also splits inside a value.
        result = subprocess.run(
            command, capture_output=True, encoding="utf-8", errors="replace", timeout=30, env={**os.environ, "LC_ALL": "en_US.UTF-8"},
        )
        return [line for line in result.stdout.split("\n") if line]

    try:
        # lsof first: a program that starts in between still shows up in ps.
        opened = output("lsof", "-nP", "-w", "+c", "0", "-u", str(os.getuid()), "-F", "pcfn")
        return parse_processes(opened, output("ps", "-axww", "-E", "-o", "pid=,ppid=,command="))
    except (OSError, subprocess.TimeoutExpired, ValueError, IndexError):
        return {}  # and never the error, which can quote someone's environment


def parse_processes(opened: list[str], listed: list[str]) -> dict[int, Process]:
    names, folders, files = {}, {}, {}
    pid = descriptor = ""
    for line in opened:
        kind, value = line[:1], line[1:]
        if kind == "p":
            pid = int(value)
        elif kind == "c":
            names[pid] = value
        elif kind == "f":
            descriptor = value
        elif kind == "n":
            files.setdefault(pid, []).append(value)
            if descriptor == "cwd":
                folders[pid] = value
    if os.getpid() not in files:
        return {}  # lsof reports some failures only by leaving processes out
    rows = (line.split(None, 2) for line in listed)
    return {
        int(row[0]): Process(
            int(row[1]), names.get(int(row[0]), "another user's process"), row[2] if len(row) > 2 else "",
            folders.get(int(row[0]), ""), tuple(files.get(int(row[0]), ())),
        ) for row in rows
    }


def own_family(processes: dict[int, Process]) -> set[int]:
    """This process, what it started, and what started it. Their arguments name these paths without using them."""
    family = {pid for pid, process in processes.items() if process.parent == os.getpid()}
    pid = os.getpid()
    while pid in processes and pid not in family:
        family.add(pid)
        pid = processes[pid].parent
    return family


def is_open(process: Process, path: Path) -> bool:
    return any(file == str(path) or file.startswith(f"{path}/") for file in (process.cwd, *process.files))


def mentions(process: Process, path: Path) -> bool:
    end = r"(?=[/\s:;,\"']|$)"
    if re.search(re.escape(str(path)).replace("/private/tmp/", "(?:/private)?/tmp/", 1) + end, process.text):
        return True
    if not process.cwd:
        return False
    relative = re.escape(os.path.relpath(path, process.cwd))
    return re.search(rf"(?<![\w./-])(?:\./)?{relative}{end}", process.text) is not None


def activity_problem(artifact: Artifact, developer: Developer, processes: dict[int, Process]) -> str | None:
    if os.getpid() not in processes:
        return "could not check which programs are running"
    family = own_family(processes)
    tools = {"uv"} if artifact.path.name == ".venv" else BUILD_TOOLS
    verify = developer.cache.with_name(developer.cache.name.replace("bt-dev-", "bt-verify-", 1))
    # package_companion.py names its result, not the folder it works in.
    paths = [artifact.path, *([developer.cache / "companion"] if STAGING_NAME.fullmatch(artifact.path.name) else [])]
    for pid, process in processes.items():
        named = pid not in family
        reason = None
        if any(is_open(process, path) or named and mentions(process, path) for path in paths):
            reason = "is using it"
        elif is_open(process, verify) or named and mentions(process, verify):
            reason = "belongs to a bt-verify run"
        elif named and process.name in tools and (is_open(process, developer.root) or mentions(process, developer.root)):
            reason = "is building or testing this checkout"
        elif process.name == "Xcode" and artifact.path.parent == XCODE_DERIVED_DATA:
            reason = "is open and may build into it"
        if reason:
            return f"{process.name} (PID {pid}) {reason}"
    return None


@contextlib.contextmanager
def cleanup_lock(developer: Developer, apply: bool) -> Iterator[bool]:
    """Whether no BT command is running. When applying, none can start until this ends."""
    path = developer.cache / LOCK
    if apply:
        developer.cache.mkdir(parents=True, exist_ok=True)
    elif not path.exists():
        yield True
        return
    with path.open("a" if apply else "r") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        if not apply:
            fcntl.flock(lock, fcntl.LOCK_UN)
        yield True


def measure(path: Path) -> int | None:
    result = subprocess.run(["du", "-sk", str(path)], capture_output=True, text=True)
    return int(result.stdout.split()[0]) * 1024 if result.returncode == 0 else None


def shown(size: int | None) -> str:
    if size is None:
        return "unknown"
    amount, unit = size / 1024, "KiB"
    for larger in ("MiB", "GiB"):
        if amount >= 1024:
            amount, unit = amount / 1024, larger
    return f"{amount:.1f} {unit}"


def remove(artifact: Artifact, cache: Path) -> None:
    if artifact.path.parent == cache and not STAGING_NAME.fullmatch(artifact.path.name):
        # Moved aside first, so a deletion that stops halfway never leaves half a build under its real name.
        aside = Path(tempfile.mkdtemp(dir=cache))
        artifact.path.rename(aside / "previous")
        shutil.rmtree(aside)
        return
    for child in artifact.path.iterdir():
        if child.name == artifact.marker:
            continue
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    shutil.rmtree(artifact.path)


def report(action: str, size: int | None, path: Path, note: str | None = None) -> None:
    print(f"{action:<13}{shown(size):>10}  {path}" + (f"\n{'':25}{note}" if note else ""), flush=True)


def clean(
    developer: Developer, apply: bool = False, venv: bool = False,
    snapshot: Callable[[], dict[int, Process]] = running_processes,
) -> int:
    environment = Artifact(developer.root / "server/.venv", "pyvenv.cfg", in_checkout=True)
    has_venv = os.path.lexists(environment.path)
    sizes, code, venv_deleted = [], 0, False
    with cleanup_lock(developer, apply) as idle:
        found = find(developer) + ([environment] if venv and has_venv else [])
        if not found:
            print("Nothing to clean in this checkout.")
        for artifact in found:
            size = measure(artifact.path)
            problem = activity_problem(artifact, developer, snapshot()) if idle else "a BT command in this checkout is still running"
            # Ownership last, right before deleting: the checks above take long enough for a folder to change.
            problem = ownership_problem(artifact, developer) or problem or ("its size could not be measured" if size is None else None)
            if problem:
                report("skip", size, artifact.path, problem)
                continue
            if apply:
                try:
                    remove(artifact, developer.cache)
                except OSError as error:
                    report("failed", size, artifact.path, f"{error}. Run this again to finish.")
                    code = 1
                    continue
                venv_deleted |= artifact is environment
            report("deleted" if apply else "would delete", size, artifact.path)
            sizes.append(size)
    if has_venv and not venv:
        report("keep", measure(environment.path), environment.path, "Add VENV=1 to include it.")
    if sizes:
        # uv and Xcode clone files, and macOS counts the shared blocks in every copy.
        print(f"{'Deleted' if apply else 'Would delete'} {shown(sum(sizes))}. Disk space gained can be less, because copies can share blocks.")
        if not apply:
            print(f"Nothing was deleted. To delete: make clean-artifacts{' VENV=1' if venv else ''} APPLY=1")
    if venv_deleted:
        print("Before the next server command: cd server && uv sync --python 3.14")
    return code


def main() -> int:
    try:
        flags = {name: os.environ.get(name, "0") for name in ("APPLY", "VENV")}
        for name, value in flags.items():
            if value not in {"0", "1"}:
                raise DevError(f"{name} must be 0 or 1.")
        if sys.platform != "darwin":
            raise DevError("clean-artifacts needs macOS, because it reads its ps and lsof.")
        return clean(Developer(Path(__file__).resolve().parent.parent), apply=flags["APPLY"] == "1", venv=flags["VENV"] == "1")
    except (DevError, OSError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Stopped. Run it again to finish.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
