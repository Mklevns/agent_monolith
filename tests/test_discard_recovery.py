"""A discarded shell snapshot names the stray files and lets the run continue."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import test_phase3
from test_phase2 import FixtureRunner
from test_phase3 import BASE, CFG, DONE, NAME, edit

from agent_harness import inside
from agent_harness.benchmarks.phase2 import choice
from agent_harness.sandbox import InvalidSnapshot, unapproved_names
from agent_harness.tools import Session, discard_message

STRAY = "printf done > out && exit 125"


def bash(i, command=STRAY):
    return json.loads(choice(i, "bash", command=command))


def collect(root, allowed):
    r = subprocess.run(
        [sys.executable, "-I", "-B", inside.__file__, "collect"],
        cwd=root,
        input=json.dumps(allowed).encode(),
        capture_output=True,
        check=True,
    )
    return json.loads(r.stdout)


class Collector(unittest.TestCase):
    def test_names_every_unapproved_file(self):
        with tempfile.TemporaryDirectory() as td:
            Path(td, "a").write_text("ok")
            Path(td, "main").write_text("binary")
            Path(td, "sub").mkdir()
            Path(td, "sub/out.txt").write_text("x")
            Path(td, "target").mkdir()
            Path(td, "target/app").write_text("skipped")
            self.assertEqual(
                collect(td, ["a"]),
                {"error": "invalid_snapshot", "unapproved": ["main", "sub/out.txt"], "more": 0},
            )
            self.assertEqual(collect(td, ["a", "main", "sub/out.txt"])["a"], [False, "ok"])

    def test_list_is_bounded_and_printable(self):
        with tempfile.TemporaryDirectory() as td:
            for i in range(11):
                Path(td, f"f{i:02}").write_text("x")
            Path(td, "bad\nname").write_text("x")
            report = collect(td, [])
            self.assertEqual(report["unapproved"], [f"f{i:02}" for i in range(8)])
            self.assertEqual(report["more"], 4)

    def test_other_violations_stay_unnamed(self):
        with tempfile.TemporaryDirectory() as td:
            Path(td, "a").write_text("ok")
            Path(td, "link").symlink_to("a")
            self.assertEqual(collect(td, ["a"]), {"error": "invalid_snapshot"})


class HostBounds(unittest.TestCase):
    def test_malformed_detail_is_dropped(self):
        ok = {"error": "invalid_snapshot", "unapproved": ["main"], "more": 2}
        self.assertEqual(unapproved_names(ok), (("main",), 2))
        for bad in (
            dict(ok, unapproved=["x"] * 9),
            dict(ok, unapproved=["a\nb"]),
            dict(ok, unapproved=["x" * 121]),
            dict(ok, unapproved=[1]),
            dict(ok, unapproved="main"),
            dict(ok, more=-1),
            dict(ok, more=True),
            dict(ok, extra=1),
        ):
            self.assertEqual(unapproved_names(bad), ((), 0), bad)

    def test_message(self):
        plain = discard_message(InvalidSnapshot("x"))
        self.assertEqual(plain, "Rejected shell output. No changes accepted.")
        named = discard_message(InvalidSnapshot("x", ("main", "out"), 3))
        self.assertIn("main, out and 3 more", named)
        self.assertIn("target/ or /tmp", named)


class Dispatch(unittest.TestCase):
    def test_result_names_the_file_and_keeps_the_tree(self):
        for scope, code in ((True, "discarded_snapshot"), (False, "invalid_tree")):
            runner = FixtureRunner()
            runner.benchmark_scope = scope
            tree = {"a": [False, "x\n"]}
            session = Session(runner, tree, {"a"})
            row = json.loads(session.dispatch(choice(1, "bash", command=STRAY)))
            self.assertEqual(row["error_code"], code)
            self.assertIn("approved set: out.", row["content"])
            self.assertEqual(session.tree, tree)
            self.assertFalse(session.closed)


class Attempt(unittest.TestCase):
    setUp = test_phase3.Gates.setUp
    play = test_phase3.Gates.play

    def test_run_continues_after_a_discard(self):
        self.runner.benchmark_scope = True
        r = self.play([bash(1), edit(2), DONE], CFG, BASE)
        self.assertEqual(r["status"], "verified", r)
        self.assertEqual(r["changed_paths"], [NAME])
        seen = self.model.requests[1]["messages"][-1]["content"]
        self.assertIn("approved set: out.", seen)

    def test_third_discard_stops(self):
        self.runner.benchmark_scope = True
        r = self.play([bash(1), bash(2), bash(3), DONE], CFG, BASE)
        self.assertEqual(r["status"], "failed_checks", r)
        self.assertEqual(r["requests"], 3)

    def test_tool_results_are_kept_host_only(self):
        self.play([bash(1), edit(2), DONE], CFG, BASE)
        outcomes = [e for e in self.events if e["kind"] == "outcome"]
        self.assertEqual(len(outcomes), 2)
        for e in outcomes:
            kept = json.loads((self.out / "blobs" / e["result_sha256"]).read_text())
            self.assertEqual(kept["status"], e["status"])
        self.assertIn(
            "approved set",
            json.loads((self.out / "blobs" / outcomes[0]["result_sha256"]).read_text())["content"],
        )


if __name__ == "__main__":
    unittest.main()
