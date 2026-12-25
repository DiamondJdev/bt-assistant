import unittest

from scripts.ci_changes import jobs_for


class JobsFor(unittest.TestCase):
    def test_jobs(self):
        every = {"server", "swift", "companion"}
        for path, expected in {
            "README.md": set(),
            "docs/DESIGN.md": set(),
            "apple/README.md": set(),
            "design/mac-11/README.md": set(),
            "deploy/compose.yaml": set(),
            "design/mac-11/system/tokens.css": {"swift"},
            "apple/BTKit/Sources/BTKit/Store/AppStore.swift": {"swift"},
            "apple/BTMac/BTMac.entitlements": {"server", "swift"},
            "editors/vscode/extension.js": {"server"},
            "server/bt/main.py": {"server", "companion"},
            "server/bt/personality/SOUL.md": {"server", "companion"},
            "server/tests/fixtures/direct/v2.json": every,
            "scripts/dev.py": every,
            "Makefile": every,
            ".github/workflows/checks.yml": every,
            "something/new": every,
        }.items():
            with self.subTest(path=path):
                self.assertEqual(jobs_for([path]), expected)

    def test_mixed(self):
        self.assertEqual(jobs_for(["README.md", "editors/vscode/extension.js"]), {"server"})


if __name__ == "__main__":
    unittest.main()
