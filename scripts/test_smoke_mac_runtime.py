import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path

SCRIPT = Path(__file__).with_name("smoke_mac_runtime.py")


class SmokeMacRuntimeTests(unittest.TestCase):
    def test_production_target_refused(self):
        for flag, target, error in (
            ("--profile", "production", "fixture profile"),
            ("--url", "ws://firefly-pi:8080/runtime/v1/ws", "loopback"),
            ("--url", "ws://127.0.0.1@firefly-pi:8080/runtime/v1/ws", "loopback"),
        ):
            with self.subTest(target=target):
                result = subprocess.run(
                    [sys.executable, str(SCRIPT), "--fixture", flag, target],
                    capture_output=True, text=True, timeout=5,
                )
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(error, result.stderr)

    def test_duplicate_finish_fails_smoke(self):
        from scripts.smoke_mac_runtime import SmokeFailure, verify_transcript

        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE turns (id TEXT PRIMARY KEY, session_id TEXT, role TEXT, text TEXT)")
            db.executemany("INSERT INTO turns VALUES (?, ?, ?, ?)", [
                ("u", "session-1", "user", "Hello"),
                ("r1", "session-1", "bt", "Hi there"),
            ])
            db.commit()
            verify_transcript(db, "session-1", "r1", "Hello", "Hi there")

            db.execute("INSERT INTO turns VALUES ('r2', 'session-1', 'bt', 'Hi there')")
            db.commit()
            with self.assertRaisesRegex(SmokeFailure, "1 user and 1 reply.*1 user and 2 replies"):
                verify_transcript(db, "session-1", "r1", "Hello", "Hi there")


if __name__ == "__main__":
    unittest.main()
