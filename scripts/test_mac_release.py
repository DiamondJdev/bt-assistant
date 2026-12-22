import json
import os
import plistlib
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import check_mac_release


class MacReleaseTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(temporary.name)
        self.git("init", "-q", "-b", "main")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "-q", "--allow-empty", "-m", "Production")
        self.commit = self.git("rev-parse", "HEAD")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "tag", "-a", "v1.2.3", "-m", "Release fixture")
        self.bundle = Path(temporary.name) / "Candidate Build" / "BT.app"
        self.plist = self.bundle / "Contents/Info.plist"
        self.runtime = self.bundle / "Contents/Resources/companion"
        python = self.runtime / "bin/python3.14"
        python.parent.mkdir(parents=True)
        python.touch()
        python.chmod(0o755)
        self.launcher = python.with_name("python3")
        self.launcher.symlink_to(python.name)
        self.entry = self.runtime / "lib/python3.14/site-packages/bt/companion/__main__.py"
        self.entry.parent.mkdir(parents=True)
        self.entry.touch()
        self.extension = self.entry.parents[2] / "_runtime.so"
        self.extension.touch()
        self.manifest = self.runtime / "manifest.json"
        self.manifest.write_text(json.dumps({
            "python": {"url": "https://example.invalid/python.tar.gz", "sha256": "a" * 64},
            "lock_sha256": "b" * 64,
            "installed_bytes": 123,
        }))
        self.info = {
            "CFBundleIdentifier": "com.diamondjdev.bt",
            "CFBundleShortVersionString": "1.2.3",
            "CFBundleVersion": "7",
            "BTBuildMode": "release",
            "BTBuildSHA": self.commit,
        }
        self.write_info()
        checker = patch.object(check_mac_release, "verify_signature", return_value=True)
        self.signature = checker.start()
        self.addCleanup(checker.stop)

    @staticmethod
    def git(*args):
        return subprocess.check_output(["git", *args], text=True).strip()

    def write_info(self, **changes):
        self.plist.write_bytes(plistlib.dumps(self.info | changes))

    def check(self, ref="refs/tags/v1.2.3", commit=None):
        return check_mac_release.check_release(ref, commit or self.commit, "refs/heads/main", self.bundle)

    def test_only_tagged_main_build_qualifies(self):
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "-q", "--allow-empty", "-m", "Main advanced")
        self.assertEqual(self.check(), [])
        self.signature.assert_any_call(self.bundle.resolve(), deep=True)
        self.signature.assert_any_call(self.launcher.resolve())
        self.signature.assert_any_call(self.extension.resolve())
        for ref in ("refs/heads/main", "refs/tags/v1.2.3-rc.1", "refs/tags/v01.2.3", "refs/tags/v9.8.7"):
            with self.subTest(ref=ref):
                self.assertTrue(self.check(ref))
        self.assertTrue(self.check(commit=self.git("rev-parse", "HEAD")))

    def test_tag_outside_main_is_blocked(self):
        self.git("switch", "-q", "-c", "development")
        self.git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                 "commit", "-q", "--allow-empty", "-m", "Development only")
        self.git("tag", "v1.2.4")
        commit = self.git("rev-parse", "HEAD")
        self.write_info(CFBundleShortVersionString="1.2.4", BTBuildSHA=commit)
        reasons = self.check("refs/tags/v1.2.4", commit)
        self.assertEqual(len(reasons), 1)
        self.assertIn("main", reasons[0])
        self.signature.assert_not_called()

    def test_unsigned_app_or_nested_code_is_blocked(self):
        for path in (self.bundle, self.launcher, self.extension):
            with self.subTest(path=path):
                failing = path.resolve()
                self.signature.side_effect = lambda candidate, **_: candidate != failing
                self.assertTrue(any("signature" in reason for reason in self.check()))

    def test_bundle_identity_build_mode_version_and_commit_must_match(self):
        for key, value in (
            ("CFBundleIdentifier", "com.diamondjdev.bt.dev"),
            ("BTBuildMode", "debug"),
            ("BTBuildMode", "profile"),
            ("BTBuildMode", ""),
            ("BTBuildSHA", "wrong"),
            ("CFBundleShortVersionString", "1.2.4"),
            ("CFBundleVersion", ""),
        ):
            with self.subTest(key=key, value=value):
                self.write_info(**{key: value})
                self.assertTrue(any(key in reason for reason in self.check()))

    def test_incomplete_runtime_is_blocked(self):
        for path in (self.launcher, self.entry, self.manifest):
            with self.subTest(path=path):
                moved = path.with_suffix(".absent")
                path.rename(moved)
                try:
                    self.assertTrue(any("companion" in reason for reason in self.check()))
                finally:
                    moved.rename(path)
        self.manifest.write_text("{}")
        self.assertTrue(any("manifest" in reason for reason in self.check()))

    def test_launcher_cannot_point_outside_bundle(self):
        outside = self.bundle.parent / "python3"
        outside.touch()
        outside.chmod(0o755)
        self.launcher.unlink()
        self.launcher.symlink_to(outside)
        self.assertTrue(any("companion" in reason for reason in self.check()))
        self.assertTrue(all(call.args[0] != outside.resolve() for call in self.signature.call_args_list))


if __name__ == "__main__":
    unittest.main()
