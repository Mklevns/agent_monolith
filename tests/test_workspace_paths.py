"""Paths under /work or starting with ./ are read as workspace-relative."""

import json
import unittest

import test_phase3
from test_phase2 import FixtureRunner
from test_phase3 import BASE, CFG, DONE, NAME, call, edit

from agent_harness.benchmarks.phase2 import choice
from agent_harness.schema import workspace_relative
from agent_harness.tools import Session


def dispatch(session, i, tool, **args):
    return json.loads(session.dispatch(choice(i, tool, **args)))


class Normalize(unittest.TestCase):
    def test_forms(self):
        for given, expected in (
            ("/work/src/a.py", "src/a.py"),
            ("/work//src/a.py", "src/a.py"),
            ("./src/a.py", "src/a.py"),
            ("././a.py", "a.py"),
            ("/work/./a.py", "a.py"),
            ("src/a.py", "src/a.py"),
            ("/workspace/a.py", "/workspace/a.py"),
            ("/etc/passwd", "/etc/passwd"),
            ("/work/../etc/passwd", "../etc/passwd"),
            ("/work", ""),
            ("log://" + "a" * 32, "log://" + "a" * 32),
        ):
            self.assertEqual(workspace_relative(given), expected, given)


class Tools(unittest.TestCase):
    def setUp(self):
        self.tree = {"src/a.py": [False, "x = 1\n"], "ro.py": [False, "y\n"]}
        self.s = Session(
            FixtureRunner(), self.tree, set(self.tree), editable={"src/a.py"}, scratch=True
        )

    def test_absolute_and_dot_paths_reach_the_same_file(self):
        self.assertIn("x = 1", dispatch(self.s, 1, "read_file", path="/work/src/a.py")["content"])
        row = dispatch(self.s, 2, "edit_file", path="./src/a.py", old="x = 1", new="x = 2")
        self.assertEqual(row["status"], "ok", row)
        self.assertEqual(self.s.tree["src/a.py"][1], "x = 2\n")
        made = dispatch(self.s, 3, "write_file", path="/work/probe.py", content="p\n")
        self.assertEqual(made["status"], "ok", made)
        self.assertEqual(set(self.s.scratch), {"probe.py"})

    def test_other_rules_still_apply(self):
        self.assertEqual(
            dispatch(self.s, 1, "read_file", path="/etc/passwd")["error_code"], "unsafe_path"
        )
        self.assertEqual(
            dispatch(self.s, 2, "read_file", path="/work/../x")["error_code"], "unsafe_path"
        )
        self.assertEqual(
            dispatch(self.s, 3, "read_file", path="/work")["error_code"], "unsafe_path"
        )
        self.assertEqual(
            dispatch(self.s, 4, "read_file", path="/work/secret.py")["error_code"], "denied"
        )
        row = dispatch(self.s, 5, "edit_file", path="/work/ro.py", old="y", new="z")
        self.assertEqual(row["error_code"], "protected_path")


class Attempt(unittest.TestCase):
    setUp = test_phase3.Gates.setUp
    play = test_phase3.Gates.play

    def test_agent_accepts_work_paths(self):
        r = self.play([call(1, path="/work/" + NAME), edit(2), DONE], CFG, BASE)
        self.assertEqual(r["status"], "verified", r)
        self.assertFalse([e for e in self.events if e["kind"] == "rejected"])


if __name__ == "__main__":
    unittest.main()
