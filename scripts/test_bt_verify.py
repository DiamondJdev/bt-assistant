import importlib.machinery
import importlib.util
import sys
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / ".agents/skills/verify-bt/scripts"

# As `xctrace export` writes them: a value appears once and is referred to by ID after that,
# and only the first of several tables with one schema names its columns.
TRACE = """<?xml version="1.0"?><trace-query-result>
<node><schema name="s"><col><mnemonic>duration</mnemonic></col><col><mnemonic>name</mnemonic></col></schema>
<row><duration id="1" fmt="2.00 ms">2000000</duration><string id="2" fmt="markdown">markdown</string></row></node>
<node><row><duration id="3" fmt="1.00 ms">1000000</duration><string ref="2"/></row><row><duration ref="1"/><sentinel/></row></node>
</trace-query-result>"""


def load(name):
    sys.dont_write_bytecode = True
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(SCRIPTS / name))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class TraceReportTests(unittest.TestCase):
    def test_reads_every_table_and_follows_references(self):
        report = load("trace-report")
        found = [(report.number(row["duration"]), report.shown(row["name"])) for row, _ in report.rows(TRACE)]
        self.assertEqual(found, [(2000000, "markdown"), (1000000, "markdown"), (2000000, "")])


class IsolationTests(unittest.TestCase):
    def test_a_run_never_uses_the_owners_bt_dev(self):
        verify = load("bt-verify")
        self.assertRegex(verify.BUNDLE_ID, r"^com\.diamondjdev\.bt\.dev\.verify-[0-9a-f]{16}$")
        self.assertNotIn("BT Dev", verify.EXECUTABLE.name)
        verify.record = lambda: {"signed_out": False}
        self.assertNotEqual(verify.app_data().name, "BT Dev")
        self.assertIn(verify.CHECKOUT, verify.app_data().name)

    def test_only_this_checkouts_server_counts_as_its_own(self):
        verify = load("bt-verify")
        commands = {1: f"python {verify.SERVER}", 2: "/private/tmp/bt-dev-501-0/BT Dev.app/Contents/MacOS/BT Dev", 3: "python /other/server/.venv/bin/bt-dev"}
        verify.command_of = commands.get
        self.assertEqual([verify.server_running(pid) for pid in commands], [True, False, False])


if __name__ == "__main__":
    unittest.main()
