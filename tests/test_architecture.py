"""Check entry points and evidence contracts across the package boundary."""

import subprocess
import sys
import unittest
from pathlib import Path

from agent_harness import common, inside, journal, snapshot
from agent_harness.benchmarks import preflight6, qualification
from agent_harness.benchmarks.pins import qualify, verify_load


class Architecture(unittest.TestCase):
    def test_production_imports(self):
        for command in ("run", "recover", "apply", "rebuild-image"):
            code = """
import sys
from agent_harness.cli import main
try:
    main([sys.argv[1],"--help"])
except SystemExit as result:
    assert result.code==0
else:
    raise AssertionError("help did not exit")
assert not any(name.startswith("agent_harness.benchmarks") for name in sys.modules)
"""
            subprocess.run(
                [sys.executable, "-c", code, command], stdout=subprocess.DEVNULL, check=True
            )

    def test_campaign_entry_points(self):
        for script in ("preflight6.py", "run6.py"):
            subprocess.run(
                [sys.executable, script, "--help"], stdout=subprocess.DEVNULL, check=True
            )
        self.assertEqual(len(qualification.identity()), 64)

    def test_shared_encoding(self):
        self.assertIs(journal.encoded, preflight6.canonical)
        self.assertIs(journal.sha, preflight6.digest)
        self.assertIs(snapshot.SKIP, inside.SKIP)
        self.assertEqual(common.encoded({"z": "π", "a": False}), rb'{"a":false,"z":"\u03c0"}')
        self.assertEqual(common.digest(Path(__file__)), common.sha(Path(__file__).read_bytes()))
        with self.assertRaises(ValueError):
            common.require(False, "invalid")
        with self.assertRaises(RuntimeError):
            common.ensure(False, "invalid")

    def test_strict_qualification(self):
        before = {i: dict(free=13200, used=0) for i in ("0", "1")}
        after = {i: dict(free=1024, used=12000) for i in before}
        self.assertEqual(qualify(before)["build"], "b13237-e985837fb")
        verify_load(before, after, 734)
        with self.assertRaises(RuntimeError):
            qualify({"0": before["0"]})
        with self.assertRaises(RuntimeError):
            verify_load(before, after, 733)
        with self.assertRaises(RuntimeError):
            verify_load(before, before, 734)
