import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("package_companion", Path(__file__).with_name("package_companion.py"))
companion = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(companion)
CACHE = Path("/private/tmp") / f"bt-companion-test-{os.getuid()}"


def snapshot(root):
    return {
        str(path.relative_to(root)): os.readlink(path) if path.is_symlink() else hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*")) if path.is_symlink() or path.is_file()
    }


@unittest.skipUnless(sys.platform == "darwin" and os.uname().machine == "arm64", "the runtime is arm64 macOS only")
class RelocatedRuntimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.base = Path(temporary.name).resolve()
        cls.staging = cls.base / "staging"
        python_root = companion.fetch_python(CACHE, cls.base)
        launcher = companion.stage_runtime(cls.staging, python_root)
        # Move, don't copy: a leftover path into the original would otherwise still work.
        cls.runtime = cls.base / "Moved App" / "Contents Dir"
        cls.runtime.parent.mkdir()
        cls.staging.rename(cls.runtime)
        cls.launcher = cls.runtime / launcher.relative_to(cls.staging)

    def python(self, *arguments, launcher=None, **environment):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as cwd:
            result = subprocess.run(
                [str(launcher or self.launcher), "-I", *arguments], cwd=cwd, capture_output=True, text=True, timeout=60,
                env={"HOME": home, "PATH": "/usr/bin:/bin", **environment},
            )
            self.assertEqual(os.listdir(home) + os.listdir(cwd), [], "the runtime wrote outside its state folder")
        return result

    def test_relocated_text_runtime(self):
        before = snapshot(self.runtime)
        result = self.python("-m", "bt.companion", "--probe")
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 1, result.stderr)
        frame = json.loads(lines[0])
        self.assertEqual(frame, {"v": 1, "type": "ready"})
        self.assertEqual(result.returncode, 0)
        # Writing into a signed app bundle would break its signature.
        self.assertEqual(snapshot(self.runtime), before)

    def test_both_providers_import_without_voice(self):
        result = self.python("-c", (
            "import json, sys, importlib.util as u, bt, bt.llm.claude, bt.llm.codex\n"
            "voice = ['pipecat', 'faster_whisper', 'whisper', 'mlx_whisper', 'numpy', 'sounddevice']\n"
            "print(json.dumps([bt.__file__, [m for m in voice if m in sys.modules or u.find_spec(m)]]))"
        ))
        self.assertEqual(result.returncode, 0, result.stderr)
        location, voice = json.loads(result.stdout)
        self.assertTrue(Path(location).is_relative_to(self.runtime), location)
        self.assertEqual(voice, [])

    def test_missing_dependency_gives_no_ready_frame(self):
        package = next(self.runtime.glob("lib/python3*/site-packages/claude_agent_sdk"), None)
        self.assertIsNotNone(package, "the Claude SDK is not packaged")
        hidden = package.with_name("hidden_sdk")
        package.rename(hidden)
        self.addCleanup(hidden.rename, package)
        result = self.python("-m", "bt.companion", "--probe")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("claude_agent_sdk", result.stderr)

    def test_api_key_is_refused(self):
        result = self.python("-m", "bt.companion", "--probe", ANTHROPIC_API_KEY="not-a-real-key")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertIn("ANTHROPIC_API_KEY", result.stderr)
        self.assertNotIn("not-a-real-key", result.stderr)

    def test_resources_ship_and_build_paths_do_not(self):
        bt = next(self.runtime.glob("lib/python3*/site-packages/bt"), None)
        self.assertIsNotNone(bt, "BT is not packaged")
        self.assertTrue((bt / "personality/SOUL.md").is_file())
        self.assertTrue(any((bt / "skills/library").rglob("*.md")))
        self.assertEqual(list(self.runtime.rglob("_bundled/claude")), [])
        private = [os.fsencode(path) for path in (ROOT, Path.home(), self.base)]
        leaks = [
            str(path.relative_to(self.runtime)) for path in self.runtime.rglob("*")
            if path.is_file() and not path.is_symlink() and any(part in path.read_bytes() for part in private)
        ]
        self.assertEqual(leaks, [])


class PackagingInputsTests(unittest.TestCase):
    def test_lock_matches_the_server(self):
        def versions(path):
            return {p["name"]: p.get("version") for p in tomllib.loads(path.read_text())["package"]}
        server = versions(ROOT / "server/uv.lock")
        ours = versions(ROOT / "server/companion/uv.lock")
        ours.pop("bt-companion")
        self.assertIn("claude-agent-sdk", ours)
        self.assertEqual({name: server.get(name) for name in ours}, ours)

    def test_wrong_archive_is_refused_before_extraction(self):
        with tempfile.TemporaryDirectory() as temporary:
            cache, into = Path(temporary, "cache"), Path(temporary, "into")
            cache.mkdir()
            into.mkdir()
            (cache / companion.PYTHON_ARCHIVE).write_bytes(b"not python")
            with patch("urllib.request.urlopen", side_effect=AssertionError("no network")):
                with self.assertRaisesRegex(companion.PackagingError, "checksum"):
                    companion.fetch_python(cache, into)
            self.assertEqual(os.listdir(into), [])

    def test_old_python_is_refused_before_any_work(self):
        with tempfile.TemporaryDirectory() as temporary:
            with patch.object(sys, "version_info", (3, 9, 6)), patch.object(companion, "fetch_python", side_effect=AssertionError("fetched")):
                with self.assertRaisesRegex(companion.PackagingError, "Python 3.12"):
                    companion.package(Path(temporary, "runtime"), Path(temporary, "cache"))

    def test_a_folder_that_is_not_a_runtime_is_never_replaced(self):
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary, "documents")
            destination.mkdir()
            (destination / "notes.txt").write_text("keep")
            with patch.object(companion, "stage_runtime", side_effect=AssertionError("staged")), patch.object(companion, "fetch_python"):
                with self.assertRaisesRegex(companion.PackagingError, "not a packaged runtime"):
                    companion.package(destination, Path(temporary, "cache"))
            self.assertEqual((destination / "notes.txt").read_text(), "keep")


if __name__ == "__main__":
    unittest.main()
