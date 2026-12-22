"""Check a tagged Mac release candidate against local Git history and its app bundle."""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import subprocess
import sys
from pathlib import Path
from xml.parsers.expat import ExpatError


RELEASE_TAG = re.compile(r"refs/tags/v((?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2})")
PRODUCTION_BUNDLE_ID = "com.diamondjdev.bt"


def git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "--no-replace-objects", *args], capture_output=True, text=True,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
    )


def verify_signature(path: Path, *, deep: bool = False) -> bool:
    command = ["/usr/bin/codesign", "--verify", "--strict"]
    if deep:
        command.append("--deep")
    result = subprocess.run([*command, "--", str(path)], capture_output=True)
    return result.returncode == 0


def bundled_file(root: Path, path: Path) -> Path | None:
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if resolved.is_relative_to(root) and resolved.is_file():
        return resolved
    return None


def valid_manifest(path: Path) -> bool:
    try:
        manifest = json.loads(path.read_bytes())
        python = manifest["python"]
        size = manifest["installed_bytes"]
        return (
            isinstance(python["url"], str) and bool(python["url"])
            and all(re.fullmatch(r"[0-9a-f]{64}", digest)
                    for digest in (python["sha256"], manifest["lock_sha256"]))
            and type(size) is int and size > 0
        )
    except (OSError, ValueError, KeyError, TypeError):
        return False


def check_companion(bundle: Path) -> tuple[list[str], set[Path]]:
    runtime = bundle / "Contents/Resources/companion"
    if not runtime.is_dir() or runtime.resolve() != runtime:
        return ["Missing embedded companion at Contents/Resources/companion."], set()

    reasons = []
    code = set()
    manifest = bundled_file(runtime, runtime / "manifest.json")
    if manifest is None or not valid_manifest(manifest):
        reasons.append("Embedded companion manifest.json is missing or invalid.")
    launcher = bundled_file(runtime, runtime / "bin/python3")
    if launcher is None or not os.access(launcher, os.X_OK):
        reasons.append("Embedded companion needs an executable bin/python3 inside the runtime.")
    else:
        code.add(launcher)
    entries = runtime.glob("lib/python3*/site-packages/bt/companion/__main__.py")
    if not any(bundled_file(runtime, entry) for entry in entries):
        reasons.append("Embedded companion is missing the bt.companion entry point.")

    # Xcode seals Resources, so verify the native code stored there separately.
    for path in runtime.rglob("*"):
        if path.suffix not in {".so", ".dylib"} and not (
            path.parent == runtime / "bin" and path.name.startswith("python")
        ):
            continue
        resolved = bundled_file(runtime, path)
        if resolved is None:
            reasons.append(f"Invalid embedded companion code path {path.relative_to(bundle)}.")
        else:
            code.add(resolved)
    return reasons, code


def check_release(ref: str, commit: str, main: str, bundle: Path) -> list[str]:
    """Return blockers using the caller's local checkout and production main ref or SHA."""
    version = RELEASE_TAG.fullmatch(ref)
    if version is None:
        return ["Use a local tag ref matching refs/tags/vMAJOR.MINOR.PATCH."]

    try:
        tagged = git("rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
        if tagged.returncode or tagged.stdout.strip() != commit:
            return ["The release tag must resolve to the supplied commit SHA."]
        main_tip = git("rev-parse", "--verify", "--end-of-options", f"{main}^{{commit}}")
        if main_tip.returncode:
            return ["The supplied production main ref or SHA must resolve locally."]
        ancestry = git("merge-base", "--is-ancestor", commit, main_tip.stdout.strip())
        if ancestry.returncode:
            return ["Local Git history must place the tagged commit on production main."]
    except OSError:
        return ["Git could not run. Check that git is installed and available on PATH."]

    bundle = bundle.resolve()
    try:
        info_path = bundled_file(bundle, bundle / "Contents/Info.plist")
        info = plistlib.loads(info_path.read_bytes()) if info_path else None
    except (OSError, ValueError, ExpatError):
        info = None
    if not isinstance(info, dict):
        return ["The app bundle needs a readable Contents/Info.plist dictionary."]

    expected = {
        "CFBundleIdentifier": PRODUCTION_BUNDLE_ID,
        "BTBuildMode": "release",
        "BTBuildSHA": commit,
        "CFBundleShortVersionString": version[1],
    }
    reasons = [f"Info.plist {key} must be {value}." for key, value in expected.items() if info.get(key) != value]
    build_number = info.get("CFBundleVersion")
    if not isinstance(build_number, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){0,2}", build_number):
        reasons.append("Info.plist CFBundleVersion must be a numeric build version.")

    runtime_reasons, code = check_companion(bundle)
    reasons.extend(runtime_reasons)
    try:
        if not verify_signature(bundle, deep=True):
            reasons.append("The app bundle signature failed strict verification.")
        for path in sorted(code):
            if not verify_signature(path):
                reasons.append(f"The signature failed strict verification for {path.relative_to(bundle)}.")
    except OSError:
        reasons.append("Could not run /usr/bin/codesign. Check the bundle on macOS.")
    return reasons


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", required=True, help="full tag ref, such as refs/tags/v1.2.3")
    parser.add_argument("--commit", required=True, help="full SHA of the commit used to build the app")
    parser.add_argument("--main", required=True, help="trusted production main ref or SHA available locally")
    parser.add_argument("--bundle", required=True, type=Path, help="path to the built BT.app")
    args = parser.parse_args()
    reasons = check_release(args.ref, args.commit, args.main, args.bundle)
    if reasons:
        print("\n".join(reasons), file=sys.stderr)
        return 1
    print("Mac release candidate passed the local eligibility checks.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
