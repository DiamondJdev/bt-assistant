#!/usr/bin/env python3
"""Stage the Mac app's text-only Python runtime: a pinned CPython, locked packages and server/bt."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
PROJECT = ROOT / "server/companion"
# To upgrade, take the new name and hash from the release's SHA256SUMS.
PYTHON_RELEASE = "20261215"
PYTHON_ARCHIVE = f"cpython-3.14.11+{PYTHON_RELEASE}-aarch64-apple-darwin-install_only_stripped.tar.gz"
PYTHON_SHA256 = "31560ea435133f1f81691492e56a84471e618ce242a835eb87e24c79c57c993c"
PYTHON_URL = f"https://github.com/astral-sh/python-build-standalone/releases/download/{PYTHON_RELEASE}/{PYTHON_ARCHIVE.replace('+', '%2B')}"
MINIMUM_MACOS = "14.0"  # BT's deployment target


class PackagingError(Exception):
    pass


def run(command, **options):
    result = subprocess.run([str(part) for part in command], capture_output=True, text=True, **options)
    if result.returncode:
        raise PackagingError(f"{command[0]} {command[1]} failed with exit code {result.returncode}:\n{result.stderr}")
    return result.stdout


def fetch_python(cache: Path, into: Path) -> Path:
    """Extract the pinned interpreter under `into`, downloading the archive once into `cache`."""
    archive = cache / PYTHON_ARCHIVE
    if not archive.exists():
        cache.mkdir(parents=True, exist_ok=True)
        partial = archive.with_suffix(".partial")
        with urllib.request.urlopen(PYTHON_URL, timeout=60) as response, partial.open("wb") as file:
            shutil.copyfileobj(response, file)
        partial.replace(archive)
    with archive.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != PYTHON_SHA256:
            raise PackagingError(f"{archive} doesn't match its recorded checksum. Delete it and try again.")
        file.seek(0)
        with tarfile.open(fileobj=file) as tar:
            tar.extractall(into, filter="data")
    return into / "python"


def stage_runtime(destination: Path, python_root: Path) -> Path:
    """Build a relocatable runtime in the new folder `destination` and return its launcher."""
    shutil.copytree(python_root, destination, symlinks=True)
    launcher = destination / "bin/python3"
    install_packages(launcher)
    site = next(destination.glob("lib/python3*/site-packages"))
    # 390 MB. BT starts its own pinned CLI, as server/Dockerfile does.
    (site / "claude_agent_sdk/_bundled/claude").unlink()
    for unused in site.glob("pip*"):
        shutil.rmtree(unused)
    copy_bt(site / "bt")
    # Console scripts start with this folder's absolute path, which breaks once the app moves.
    for script in (destination / "bin").iterdir():
        if script.name not in {"python", "python3", os.path.basename(os.path.realpath(launcher))}:
            script.unlink()
    # Compiled now and never checked again, so Python doesn't write into the signed app.
    run([launcher, "-I", "-m", "compileall", "-q", "-f", "--invalidation-mode", "unchecked-hash",
         "-s", destination, "-x", r"/(test|lib2to3)/", destination / "lib"])
    return launcher


def install_packages(launcher):
    with tempfile.TemporaryDirectory() as temporary:
        requirements = Path(temporary, "requirements.txt")
        run(["uv", "export", "--no-config", "--project", PROJECT, "--frozen", "--no-emit-project", "-q", "-o", requirements])
        run([
            "uv", "pip", "install", "--no-config", "--python", launcher, "--break-system-packages",
            "--require-hashes", "--no-deps", "--only-binary", ":all:", "--link-mode", "copy",
            # Otherwise uv may pick wheels that need this Mac's newer macOS.
            "--python-platform", "aarch64-apple-darwin", "-r", requirements,
        ], env={**os.environ, "MACOSX_DEPLOYMENT_TARGET": MINIMUM_MACOS})


def copy_bt(destination):
    # Git's list leaves out ignored files such as .env, databases and memories.
    source = ROOT / "server/bt"
    for name in run(["git", "-C", source, "ls-files", "-z", "--cached", "--others", "--exclude-standard"]).split("\0"):
        if name and (source / name).is_file():
            (destination / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / name, destination / name)


def package(destination: Path, cache: Path) -> dict:
    """Replace `destination` with a fresh runtime and its manifest."""
    if sys.version_info < (3, 12):
        raise PackagingError("Packaging needs Python 3.12 or later. Try again with PYTHON=/path/to/python3.")
    if destination.exists() and not (destination / "manifest.json").is_file():
        raise PackagingError(f"{destination} is not a packaged runtime, so it was left alone.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        staged = Path(temporary, "runtime")
        stage_runtime(staged, fetch_python(cache, Path(temporary)))
        manifest = {
            "python": {"url": PYTHON_URL, "sha256": PYTHON_SHA256},
            "lock_sha256": hashlib.sha256((PROJECT / "uv.lock").read_bytes()).hexdigest(),
            "installed_bytes": sum(path.lstat().st_size for path in staged.rglob("*") if not path.is_dir()),
        }
        (staged / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        if destination.exists():
            destination.rename(Path(temporary, "previous"))
        staged.rename(destination)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--cache", type=Path, required=True, help="where to keep the downloaded Python archive")
    args = parser.parse_args()
    try:
        print(json.dumps(package(args.destination, args.cache), indent=2))
    except (PackagingError, OSError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
