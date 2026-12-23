#!/usr/bin/env python3
"""Check what a temporary chat leaves on this Mac, with real Claude turns. Run it again before allowing a new version.

    cd server && uv run python ../scripts/audit_temporary_chat.py [control|chat|stop|companion-killed|app-gone ...]

It uses the Claude sign-in BT already uses and spends about six short turns. Text is made up, each run has its own
markers, and they are never printed. Only file names and counts are. Everything it makes is removed at the end.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

SERVER = Path(__file__).resolve().parents[1] / "server"
HOME = Path.home()
# Where Claude Code, Codex and BT keep things. Only files changed during the run are searched.
OUTSIDE = [
    HOME / ".claude", HOME / ".claude.json", HOME / ".codex", HOME / ".cache", HOME / ".local/state",
    HOME / ".local/share/claude", HOME / "Library/Logs", HOME / "Library/Caches/claude-cli-nodejs",
    HOME / "Library/Application Support/BT", HOME / "Library/Application Support/BT Dev",
    Path(f"/private/tmp/claude-{os.getuid()}"),
]
# Lets the version being checked through the gate, for this process only.
SERVE = (
    "import sys; from bt.companion import temporary, __main__ as m; "
    "temporary.TESTED['claude'] = frozenset({sys.argv.pop()}); sys.exit(m.main())"
)
MODEL = "haiku"
TURN_SECONDS = 180


def needles(text: str) -> list[bytes]:
    raw = text.encode()
    shifted = [base64.b64encode(b"\0" * pad + raw)[4:-4] for pad in range(3)]
    return [raw, text.encode("utf-16-le"), *shifted]


def files(roots: Iterable[Path]) -> Iterator[Path]:
    for root in roots:
        if root.is_file():
            yield root
        for folder, _, names in os.walk(root):
            yield from (Path(folder, name) for name in names)


def holding(paths: Iterable[Path], texts: list[str], since: float = 0) -> tuple[list[Path], int]:
    """Files changed after `since` that hold any of `texts`, and how many were read."""
    wanted, found, read = [n for text in texts for n in needles(text)], [], 0
    for path in paths:
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_mtime < since:
                continue
            data = path.read_bytes()
        except OSError:
            continue
        read += 1
        if any(n in data for n in wanted):
            found.append(path)
    return found, read


class Companion:
    """The real companion, started the way CompanionProcess.swift starts it, in a throwaway profile."""

    def __init__(self, root: Path, profile: str, version: str):
        self.state, self.tmp = root / "companion", root / "tmp"
        self.kept = self.tmp / f"bt-temporary-{profile}"
        self.state.mkdir(exist_ok=True)
        self.tmp.mkdir(exist_ok=True)
        user = os.environ["USER"]
        self.process = subprocess.Popen(
            [sys.executable, "-c", SERVE, "--serve", version], cwd=self.state, stdin=-1, stdout=-1, stderr=-3, text=True,
            env={
                "HOME": str(HOME), "USER": user, "LOGNAME": user, "SHELL": os.environ.get("SHELL", "/bin/zsh"),
                "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "TMPDIR": str(self.tmp), "BT_PROFILE": profile,
                "PYTHONPATH": str(SERVER),
            },
        )
        self.read()  # ready

    def send(self, kind: str, **body: Any) -> None:
        self.process.stdin.write(json.dumps({"v": 1, "type": kind, "id": "t1", "body": body}) + "\n")
        self.process.stdin.flush()

    def read(self) -> dict[str, Any]:
        return json.loads(self.process.stdout.readline())

    def start(self, *texts: str) -> None:
        history = [{"role": "bt" if i % 2 else "user", "text": text} for i, text in enumerate(texts)]
        self.send(
            "start", temporary=True, provider="claude", session_id="temporary", model=MODEL, history=history,
            revision=len(history), seen_revision=0, resume_ref=None, tools=[],
        )

    def until(self, kind: str) -> dict[str, Any]:
        signal.alarm(TURN_SECONDS)
        try:
            while (frame := self.read())["type"] != kind:
                if frame["type"] in ("ended", "error"):
                    raise RuntimeError(f"The turn failed: {frame['body'].get('status')} {frame['body'].get('code')}")
            return frame["body"]
        finally:
            signal.alarm(0)

    def left(self) -> list[str]:
        return sorted(str(p.relative_to(self.kept)).split("/", 1)[-1] for p in files([self.kept]))

    def survivors(self) -> int:
        """Processes of its group still running after a few seconds."""
        for _ in range(50):
            found = subprocess.run(["/usr/bin/pgrep", "-g", str(self.process.pid)], capture_output=True, text=True).stdout.split()
            if not found:
                return 0
            time.sleep(0.1)
        return len(found)

    def close(self) -> None:
        self.process.stdin.close()
        self.process.wait(15)


LONG = "Then write the numbers from 1 to 300 as words."


def chat(companion: Companion, marker: str) -> None:
    companion.start(f"My code word is {marker}. Repeat it once.")
    first = companion.until("ended")
    companion.start(f"My code word is {marker}. Repeat it once.", first.get("text", ""), "What was my code word?")
    companion.until("delta")
    held = companion.left()
    second = companion.until("ended")
    print("  turns:", first["status"], second["status"], "| remembered the word:", marker in second.get("text", ""))
    print("  files while the second turn ran:", held)
    print("  files after each turn ended:", companion.left())
    companion.close()


def stop(companion: Companion, marker: str) -> None:
    companion.start(f"Repeat {marker} once. {LONG}")
    companion.until("delta")
    companion.send("interrupt")
    print("  turn:", companion.until("ended")["status"], "| files left:", companion.left())
    companion.close()


def companion_killed(companion: Companion, marker: str) -> None:
    companion.start(f"Repeat {marker} once. {LONG}")
    companion.until("delta")
    companion.process.send_signal(signal.SIGKILL)
    companion.process.wait()
    print("  processes still running:", companion.survivors())
    print("  files left for the app to remove:", companion.left())
    print("  of those, holding the marker:", len(holding(files([companion.kept]), [marker])[0]))


def app_gone(companion: Companion, marker: str) -> None:
    companion.start(f"Repeat {marker} once. {LONG}")
    companion.until("delta")
    companion.close()
    print("  processes still running:", companion.survivors(), "| files left:", companion.left())


def control(root: Path, cli: str, marker: str) -> None:
    """A turn that does save its session, to show the search would find one."""
    config = root / "control"
    config.mkdir()
    subprocess.run(
        [cli, "--print", "--model", MODEL, "--tools", "", "--setting-sources=", "--strict-mcp-config", f"Repeat {marker} once."],
        cwd=config, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120, check=True,
        env={
            "HOME": str(HOME), "USER": os.environ["USER"], "PATH": "/usr/bin:/bin", "TMPDIR": str(config),
            "CLAUDE_CONFIG_DIR": str(config), "CLAUDE_SECURESTORAGE_CONFIG_DIR": "",
        },
    )
    found = holding(files([config]), [marker])[0]
    print("  files holding the marker:", len(found), "| a saved session:", any(p.suffix == ".jsonl" for p in found))
    shutil.rmtree(config)


def in_system_log(texts: list[str], since: float) -> list[str]:
    """Names of the processes that logged any of `texts`."""
    minutes = int((time.time() - since) / 60) + 1
    asked = " OR ".join(f'eventMessage CONTAINS "{text}"' for text in texts)
    out = subprocess.run(
        ["/usr/bin/log", "show", "--last", f"{minutes}m", "--info", "--debug", "--style", "ndjson", "--predicate", asked],
        capture_output=True, text=True,
    ).stdout
    lines = [json.loads(line) for line in out.splitlines() if any(text in line for text in texts)]
    # The query names the markers too, and `log` records it.
    return sorted({name for line in lines if (name := Path(line.get("processImagePath", "?")).name) != "log"})


SCENARIOS = {"chat": chat, "stop": stop, "companion-killed": companion_killed, "app-gone": app_gone}


def timed_out(*_: object) -> None:
    raise TimeoutError(f"The companion said nothing useful for {TURN_SECONDS} seconds.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("scenarios", nargs="*", choices=["control", *SCENARIOS], default=["control", *SCENARIOS])
    chosen = parser.parse_args().scenarios

    from bt.companion.profiles import login_path

    cli = shutil.which("claude", path=login_path(os.environ.get("SHELL", "/bin/zsh"))) or sys.exit("claude isn't installed.")
    version = re.split(r"\s", subprocess.run([cli, "--version"], capture_output=True, text=True, check=True).stdout)[0]
    print(f"Claude Code {version}")
    since, profile = time.time() - 1, f"audit-{secrets.token_hex(8)}"
    root = Path(tempfile.mkdtemp(prefix="bt-audit-")).resolve()
    markers = []
    signal.signal(signal.SIGALRM, timed_out)
    try:
        for name in chosen:
            markers.append(marker := f"zq{secrets.token_hex(10)}")
            print(f"{name}:")
            if name == "control":
                control(root, cli, marker)
            else:
                companion = Companion(root, profile, version)
                try:
                    SCENARIOS[name](companion, marker)
                finally:
                    companion.process.kill()  # does nothing once it has ended
        time.sleep(3)
        texts = [*markers, profile]
        found, read = holding(files([root]), texts)
        print(f"in the throwaway profile: {len(found)} of {read} files hold a marker or the profile's name")
        print("  names:", sorted({str(p.relative_to(root)) for p in found}))
        found, read = holding(files(OUTSIDE), texts, since)
        named = [p for p in files(OUTSIDE) if profile in str(p)]
        print(f"outside it: {len(found)} of {read} changed files hold one, {len(named)} have the profile in their path")
        print("  files:", [str(p).replace(str(HOME), "~") for p in found])
        print("processes that logged one:", in_system_log(texts, since))
    finally:
        shutil.rmtree(root)


if __name__ == "__main__":
    main()
