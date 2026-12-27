import contextlib
import io
import os
import plistlib
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import clean_artifacts as cleaner
import dev

IDLE = {os.getpid(): cleaner.Process(os.getppid(), "Python")}
VENV = "server/.venv"


class CleanArtifactsTests(unittest.TestCase):
    """Everything here is a throwaway checkout, cache folder and Xcode folder."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.xcode = self.base / "DerivedData"
        self.developer = self.checkout("one")
        self.root, self.cache = self.developer.root, self.developer.cache
        self.processes = IDLE

    def checkout(self, name):
        root = self.base / name
        for file in ("apple/BTKit/Package.swift", "server/pyproject.toml"):
            self.write(root / file)
        self.write(root / ".gitignore", ".venv/\n.build/\n")
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(["git", "-C", str(root), "add", "."], check=True)
        developer = dev.Developer(root)
        developer.cache = self.base / f"bt-dev-{name}"
        for file in (
            "swift/debug/a.o", "derived-data-debug/info.plist", "derived-data-debug/Build/app", "derived-data-profile/Build/app",
            "companion/manifest.json", "tmpab12cd_x/runtime/lib", "downloads/python.tar.gz", "logs/build.log", "notes/fix.patch", "run.sh",
        ):
            self.write(developer.cache / file)
        self.workspace(developer.cache / "derived-data-debug", root / "apple/BT.xcodeproj")
        self.write(root / "apple/BTKit/.build/debug/b.o")
        self.write(root / VENV / "pyvenv.cfg")
        self.write(root / VENV / "lib/big.py", "x" * 100_000)
        self.workspace(self.xcode / f"BT-{name}", root / "apple/BT.xcodeproj")
        return developer

    def write(self, path, text="x"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def workspace(self, folder, project):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "info.plist").write_bytes(plistlib.dumps({"WorkspacePath": str(project)}))

    def clean(self, processes=None, developer=None, **options):
        def snapshot():
            return self.processes if processes is None else processes
        output = io.StringIO()
        with patch.object(cleaner, "XCODE_DERIVED_DATA", self.xcode), contextlib.redirect_stdout(output):
            self.code = cleaner.clean(developer or self.developer, snapshot=snapshot, **options)
        return output.getvalue()

    def files(self, *folders):
        return {str(path) for folder in folders or (self.base,) for path in folder.rglob("*")}

    def built(self):
        return [self.cache / name for name in ("swift", "derived-data-debug", "derived-data-profile", "companion", "tmpab12cd_x")] + [
            self.root / "apple/BTKit/.build", self.xcode / "BT-one"]

    def assert_kept(self, *paths):
        for path in paths:
            self.assertTrue(path.exists(), path)

    def assert_gone(self, *paths):
        for path in paths:
            self.assertFalse(path.exists(), path)

    def test_preview_lists_paths_and_sizes_and_changes_nothing(self):
        before = self.files()
        output = self.clean()
        self.assertEqual(self.files(), before)
        for path in self.built():
            self.assertRegex(output, rf"would delete +[\d.]+ [KMG]iB +{path}\n")
        self.assertRegex(output, rf"keep +1\d\d\.\d KiB +{self.root / VENV}\n.*VENV=1")
        self.assertIn("APPLY=1", output)

    def test_apply_deletes_build_output_and_keeps_everything_else(self):
        output = self.clean(apply=True)
        self.assertEqual(self.code, 0)
        self.assertIn("deleted", output)
        self.assert_gone(*self.built())
        self.assert_kept(*(self.cache / name for name in ("logs/build.log", "notes/fix.patch", "run.sh", "downloads/python.tar.gz")))
        self.assert_kept(self.root / VENV / "lib/big.py", self.root / "apple/BTKit/Package.swift")

    def test_the_venv_needs_its_own_flag(self):
        self.assertIn("would delete", self.clean(venv=True))
        self.assert_kept(self.root / VENV)
        output = self.clean(apply=True, venv=True)
        self.assert_gone(self.root / VENV)
        self.assertIn("uv sync --python 3.14", output)

    def test_a_second_run_finds_nothing(self):
        self.clean(apply=True, venv=True)
        before = self.files()
        self.assertIn("Nothing to clean", self.clean(apply=True, venv=True))
        self.assertEqual((self.code, self.files()), (0, before))

    def test_another_checkout_is_never_touched(self):
        other = self.checkout("one-two")  # its path starts with this one's
        folders = (other.root, other.cache, self.xcode / "BT-one-two")
        before = self.files(*folders)
        output = self.clean(apply=True, venv=True)
        self.assertEqual(self.files(*folders), before)
        self.assertNotIn("one-two", output)

    def test_links_to_another_checkout_are_skipped(self):
        other = self.checkout("two")
        self.clean(apply=True, venv=True)
        for link, target in ((self.root / VENV, other.root / VENV), (self.cache / "swift", other.cache / "swift")):
            link.symlink_to(target)
        output = self.clean(apply=True, venv=True)
        self.assertEqual(output.count("skip"), 2)
        self.assert_kept(self.root / VENV / "lib/big.py", self.cache / "swift/debug/a.o")

    def test_a_linked_parent_folder_is_skipped(self):
        other = self.checkout("two")
        self.clean(apply=True, venv=True)
        (self.root / "server").rename(self.root / "old-server")
        (self.root / "server").symlink_to(other.root / "server")
        self.assertIn("skip", self.clean(apply=True, venv=True))
        self.assert_kept(other.root / VENV / "lib/big.py")

    def test_derived_data_built_for_another_checkout_is_skipped(self):
        self.workspace(self.cache / "derived-data-debug", self.base / "two/apple/BT.xcodeproj")
        self.assertIn("another checkout", self.clean(apply=True))
        self.assert_kept(self.cache / "derived-data-debug/Build/app")

    def test_tracked_files_are_skipped(self):
        subprocess.run(["git", "-C", str(self.root), "add", "-f", "apple/BTKit/.build"], check=True)
        self.assertIn("tracked", self.clean(apply=True))
        self.assert_kept(self.root / "apple/BTKit/.build/debug/b.o")

    def test_a_folder_that_is_no_venv_is_skipped(self):
        (self.root / VENV / "pyvenv.cfg").unlink()
        self.assertIn("skip", self.clean(apply=True, venv=True))
        self.assert_kept(self.root / VENV / "lib/big.py")

    def test_a_running_make_command_blocks_cleanup(self):
        def build(command, **options):
            if command[0] == "swift":
                self.assertIn("still running", self.clean(apply=True, venv=True))
                self.assertIn("still running", self.clean())
                self.assert_kept(*self.built(), self.root / VENV)
                return "Executed 2 tests"
            return ""
        with patch.object(self.developer, "mac_tools"), patch.object(self.developer, "run", side_effect=build) as run:
            self.developer.test("swift", "")
        run.assert_called_once()
        self.clean(apply=True)
        self.assert_gone(*self.built())

    def test_every_command_holds_the_lock_while_it_runs(self):
        for file in ("bin/python", "bin/bt-dev"):
            self.write(self.root / VENV / file)
        commands = {
            "build": lambda: self.developer.build("debug"), "companion": self.developer.companion, "server": self.developer.server,
            "test": lambda: self.developer.test("swift", ""), "run": lambda: self.developer.launch("debug", False),
        }
        for name, command in commands.items():
            with self.subTest(command=name):
                held = []
                def run(arguments, **options):
                    held.append("still running" in self.clean())
                    return "a" * 40 if arguments[0] == "git" else "[]"
                with patch.object(self.developer, "mac_tools"), patch.object(self.developer, "require"), \
                        patch.object(self.developer, "run", side_effect=run), \
                        patch.object(Path, "is_dir", return_value=True) if name == "run" else contextlib.nullcontext():
                    command()
                self.assertTrue(held and all(held), held)

    def test_processes_block_only_what_they_use(self):
        venv, swift = self.root / VENV, self.cache / "swift"
        cases = {
            "open file": (cleaner.Process(1, "x", files=(str(swift / "debug/a.o"),)), swift),
            "argument": (cleaner.Process(1, "x", text=f"x --scratch-path {swift}"), swift),
            "environment": (cleaner.Process(1, "Python", text=f"Python a.py VIRTUAL_ENV={venv} A=1"), venv),
            "relative argument": (cleaner.Process(1, "x", text=".venv/bin/python a.py", cwd=str(self.root / "server")), venv),
        }
        for name, (process, used) in cases.items():
            with self.subTest(name):
                output = self.clean(processes={**IDLE, 7: process}, venv=True)
                self.assertRegex(output, rf"skip +[\d.]+ KiB +{used}\n.*PID 7")
                self.assertEqual(output.count("skip"), 1)

    def test_a_similar_path_is_not_in_use(self):
        process = cleaner.Process(1, "x", files=(f"{self.cache}/swift-old/a",), text=f"x {self.cache}/swift-old {self.base}/two/{VENV}/bin/python")
        self.assertNotIn("skip", self.clean(processes={**IDLE, 7: process}, venv=True))

    def test_a_build_tool_or_verify_run_blocks_what_it_may_use(self):
        verify = self.cache.with_name("bt-verify-one")
        venv = [self.root / VENV]
        for process, blocked in (
            (cleaner.Process(1, "swift-build", cwd=str(self.root / "apple/BTKit")), self.built()),
            (cleaner.Process(1, "xcodebuild", text=f"xcodebuild -project {self.root}/apple/BT.xcodeproj"), self.built()),
            (cleaner.Process(1, "uv", cwd=str(self.root / "server")), venv),
            (cleaner.Process(1, "Python", files=(str(verify / "server.log"),)), self.built() + venv),
        ):
            with self.subTest(process.name):
                output = self.clean(processes={**IDLE, 7: process}, venv=True)
                skipped = [line.split()[-1] for line in output.splitlines() if line.startswith("skip")]
                self.assertEqual(skipped, [str(path) for path in blocked])

    def test_an_open_xcode_blocks_only_its_own_folder(self):
        self.clean(processes={**IDLE, 7: cleaner.Process(1, "Xcode")}, apply=True)
        self.assert_kept(self.xcode / "BT-one")
        self.assert_gone(self.cache / "swift")

    def test_the_shell_that_runs_cleanup_does_not_block_it(self):
        text = f"zsh -c make clean-artifacts; ls {self.cache}/swift VIRTUAL_ENV={self.root / VENV}"
        processes = {os.getpid(): cleaner.Process(7, "Python", text=text), 7: cleaner.Process(1, "zsh", text=text), 8: cleaner.Process(os.getpid(), "ps", text=text)}
        self.assertNotIn("skip", self.clean(processes=processes, venv=True))
        # BT Dev can start the agent that runs this, so its open files still count.
        processes[7] = cleaner.Process(1, "BT Dev", files=(f"{self.cache}/derived-data-debug/Build/app",))
        self.assertEqual(self.clean(processes=processes).count("skip"), 1)

    def test_unknown_activity_deletes_nothing(self):
        for processes in ({}, {7: cleaner.Process(1, "x")}):
            output = self.clean(processes=processes, apply=True, venv=True)
            self.assertIn("could not check", output)
            self.assert_kept(*self.built(), self.root / VENV)

    def test_work_that_starts_during_cleanup_protects_the_rest(self):
        calls = []
        def snapshot():
            calls.append(1)
            return IDLE if len(calls) == 1 else {**IDLE, 7: cleaner.Process(1, "swift-build", cwd=str(self.root))}
        with patch.object(cleaner, "XCODE_DERIVED_DATA", self.xcode), contextlib.redirect_stdout(io.StringIO()) as output:
            cleaner.clean(self.developer, apply=True, snapshot=snapshot)
        self.assertEqual(output.getvalue().count("deleted "), 1)

    def test_a_failed_deletion_is_reported_and_finished_next_time(self):
        real = cleaner.shutil.rmtree
        def fail(path, *args, **options):
            if Path(path).name == "Build":
                raise PermissionError("denied")
            real(path, *args, **options)
        self.write(self.xcode / "BT-one/Build/x")
        with patch.object(cleaner.shutil, "rmtree", side_effect=fail):
            self.assertIn("denied", self.clean(apply=True))
        self.assertEqual(self.code, 1)
        self.assert_gone(self.cache / "swift", self.cache / "companion")
        self.clean(apply=True)  # info.plist, which says whose folder it is, goes last
        self.assert_gone(*self.built())

    def test_a_folder_swapped_for_a_link_after_the_checks_is_skipped(self):
        other, venv = self.checkout("two"), self.root / VENV
        self.clean(apply=True)  # so the venv is the only thing left to check
        def snapshot():
            if not venv.is_symlink():
                venv.rename(self.root / "moved")
                venv.symlink_to(other.root / VENV)
            return IDLE
        with patch.object(cleaner, "XCODE_DERIVED_DATA", self.xcode), contextlib.redirect_stdout(io.StringIO()):
            cleaner.clean(self.developer, apply=True, venv=True, snapshot=snapshot)
        self.assert_kept(other.root / VENV / "lib/big.py")

    def test_an_interrupted_deletion_never_leaves_half_a_runtime(self):
        real = cleaner.shutil.rmtree
        def interrupt(path, *args, **options):
            if any(child.name == "manifest.json" for child in Path(path).rglob("*")):
                raise KeyboardInterrupt
            real(path, *args, **options)
        with patch.object(cleaner.shutil, "rmtree", side_effect=interrupt), self.assertRaises(KeyboardInterrupt):
            self.clean(apply=True)
        self.assert_gone(self.cache / "companion")
        self.clean(apply=True)
        self.assertEqual({path.name for path in self.cache.iterdir()}, {"downloads", "logs", "notes", "run.sh", dev.LOCK})

    def test_damaged_xcode_records_do_no_harm(self):
        self.write(self.xcode / "Other-a/info.plist", '<?xml version="1.0"?><plist><dict><key>Work')
        (self.xcode / "Other-b").mkdir()
        (self.xcode / "Other-b/info.plist").write_bytes(plistlib.dumps({"WorkspacePath": ["a"]}))
        self.write(self.cache / "derived-data-debug/info.plist", "")
        self.clean(apply=True)
        self.assert_kept(self.xcode / "Other-a", self.xcode / "Other-b")
        self.assert_gone(*self.built())  # the cache folder's name already says whose it is

    def test_packaging_without_make_protects_its_staging_folder(self):
        process = cleaner.Process(1, "Python", text=f"Python scripts/package_companion.py {self.cache}/companion --cache x")
        self.clean(processes={**IDLE, 7: process}, apply=True)
        self.assert_kept(self.cache / "companion", self.cache / "tmpab12cd_x")
        self.assert_gone(self.cache / "swift")

    def test_an_empty_folder_still_gets_the_closing_lines(self):
        self.clean(apply=True)
        (self.cache / "swift").mkdir()
        with patch.object(cleaner, "measure", return_value=0):
            self.assertIn("APPLY=1", self.clean())

    def test_process_listing_survives_odd_text_and_never_prints_it(self):
        def answers(ps, lsof):
            return lambda command, **options: subprocess.CompletedProcess(command, 0, ps if command[0] == "ps" else lsof)
        me = os.getpid()
        lsof = f"p{me}\ncPython\nfcwd\nn/\np7\ncx\nf3\nn/a\u2028b\n"
        with patch.object(cleaner.subprocess, "run", side_effect=answers(f"{me} 1 Python\n7 1 x A=1\u2028KEY=secret z\n", lsof)):
            found = cleaner.running_processes()
        self.assertEqual(found[7].files, ("/a\u2028b",))
        self.assertIn("KEY=secret", found[7].text)
        for ps, files in ((f"{me} 1 Python\nKEY=secret x\n", lsof), (f"{me} 1 Python\n", "pKEY=secret\n"), (f"{me} 1 Python\n", "p7\ncx\nf3\nn/a\n")):
            with patch.object(cleaner.subprocess, "run", side_effect=answers(ps, files)):
                self.assertEqual(cleaner.running_processes(), {})

    @unittest.skipUnless(sys.platform == "darwin", "cleanup reads macOS's ps and lsof")
    def test_real_processes_are_seen(self):
        script = "import sys, time; keep = open(sys.argv[1]) if len(sys.argv) > 1 else None; time.sleep(60)"
        swift, venv = self.cache / "swift", self.root / VENV
        cases = (
            (swift, [str(swift / "debug/a.o")], {}), (venv, [], {"env": {**os.environ, "VIRTUAL_ENV": str(venv)}}),
            (self.cache / "companion", [], {"cwd": self.cache / "companion"}),
        )
        for used, arguments, options in cases:
            with self.subTest(used.name):
                # Started through a shell that exits, because cleanup ignores the arguments of its own children.
                command = ["sh", "-c", '"$@" >/dev/null & echo $!', "sh", sys.executable, "-c", script, *arguments]
                pid = int(subprocess.run(command, stdout=subprocess.PIPE, check=True, **options).stdout)
                try:
                    time.sleep(0.5)
                    self.processes = cleaner.running_processes()
                    output = self.clean(venv=True)
                    self.assertRegex(output, rf"skip +[\d.]+ KiB +{used}\n.*PID {pid}")
                    # Using the runtime also protects the folder it may be packaged in.
                    self.assertEqual(output.count("skip"), 2 if used.name == "companion" else 1)
                finally:
                    os.kill(pid, signal.SIGKILL)
                    time.sleep(0.2)
        accented = self.base / "é/a"
        self.write(accented)
        with accented.open(), patch.dict(os.environ, {"LC_ALL": "C"}):
            self.assertTrue(cleaner.is_open(cleaner.running_processes()[os.getpid()], accented.parent))
        self.processes = cleaner.running_processes()
        self.assertNotIn("skip", self.clean(apply=True, venv=True))


class CommandTests(unittest.TestCase):
    def test_flags_must_be_exact(self):
        for name in ("APPLY", "VENV"):
            with patch.dict(os.environ, {"APPLY": "0", "VENV": "0", name: "yes"}), patch.object(cleaner, "clean") as clean, \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cleaner.main(), 1)
            clean.assert_not_called()

    def test_make_ignores_flags_from_the_environment(self):
        root = Path(__file__).resolve().parents[1]
        def flags(*arguments):
            command = ["make", "-s", "clean-artifacts", "PYTHON=echo $$APPLY $$VENV #", *arguments]
            return subprocess.run(command, cwd=root, env={**os.environ, "APPLY": "1", "VENV": "1"}, capture_output=True, text=True).stdout.split()
        self.assertEqual(flags(), ["0", "0"])
        self.assertEqual(flags("APPLY=1"), ["1", "0"])


if __name__ == "__main__":
    unittest.main()
