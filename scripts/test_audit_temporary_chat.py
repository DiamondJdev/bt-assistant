import unittest

from scripts.audit_temporary_chat import Companion


class UntilTests(unittest.TestCase):
    def companion(self, *kinds: str) -> Companion:
        made = Companion.__new__(Companion)
        frames = iter({"type": kind, "body": {"status": "failed", "code": "auth"}} for kind in kinds)
        made.read = lambda: next(frames)
        return made

    def test_a_turn_that_ends_early_stops_the_audit(self):
        with self.assertRaisesRegex(RuntimeError, "auth"):
            self.companion("activity", "ended").until("delta")

    def test_it_returns_the_frame_it_waited_for(self):
        self.assertEqual(self.companion("delta", "ended").until("ended")["code"], "auth")


if __name__ == "__main__":
    unittest.main()
