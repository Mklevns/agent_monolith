import argparse
import json
import os
import struct
import tempfile
import unittest
from contextlib import chdir, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from test_phase2 import FixtureRunner

from agent_harness import gguf, inside, interventions, journal, sandbox, snapshot
from agent_harness.benchmarks import benchmark, phase4, phase5, qualification
from agent_harness.output import result


class VerificationRunner(FixtureRunner):
    run = sandbox.Runner.run


class Correctness(unittest.TestCase):
    def test_public_cli_does_not_require_parent(self):
        with (
            patch.object(qualification, "load", side_effect=AssertionError),
            redirect_stdout(StringIO()),
        ):
            for phase in (phase4, phase5):
                with self.assertRaises(SystemExit) as end:
                    phase.main(["--help"])
                self.assertEqual(end.exception.code, 0)
                self.assertEqual(phase.main(["plan"]), 0)
            with patch("agent_harness.benchmarks.metrics.audit", return_value={"status": "pass"}):
                self.assertEqual(phase4.main(["audit", "suite"]), 0)
            with patch.object(phase5, "checkcopy"), patch.object(phase5, "details"):
                self.assertEqual(phase5.main(["audit", "--suite", "suite"]), 0)
            path = Path(__file__)
            self.assertEqual(
                qualification.resolve_model(path, argparse.ArgumentParser()), path.resolve()
            )

    def test_child_status_is_not_transport_status(self):
        runner = VerificationRunner()
        for cmd in ("exit 125", "exit 126", "exit 127", "sleep 4"):
            with self.subTest(cmd=cmd):
                case = dict(hidden={}, command=cmd, expected="")
                verdict = benchmark.check(runner, case, {}, 1, lambda: 0)
                self.assertEqual(verdict["status"], "failed_checks")
                row = verdict["checks"][0]
                self.assertEqual(row["timeout"], cmd == "sleep 4")
                self.assertEqual(row["exit_code"], None if row["timeout"] else int(cmd[-3:]))

    def test_transport_errors_still_raise(self):
        runner = VerificationRunner()
        for code, timeout in ((125, False), (126, False), (127, False), (0, True), (0, False)):
            ok = dict(code=0, timeout=False, stdout="", stderr="", omitted=0, seconds=0.01)
            with patch.object(
                runner, "pod", side_effect=[ok, dict(ok, code=code, timeout=timeout)]
            ):
                with self.assertRaises(RuntimeError):
                    runner.run({}, set(), ["/usr/bin/true"])

    def test_build_artifacts_pruned(self):
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            self.assertEqual(inside.SKIP, snapshot.SKIP)
            Path("target").mkdir()
            Path("target/a").touch()
            os.link("target/a", "target/b")
            Path("target/c").symlink_to("a")
            self.assertEqual(inside.collect(set()), {})
            Path("bad").symlink_to("target/a")
            with self.assertRaises(ValueError):
                inside.collect({"bad"})

    def test_recover_without_publishing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "run"
            before = {"a/b/c": [False, "text"], "a/b/d": [True, "other"]}
            after = {"a": [False, "file"]}
            config = dict(allowed=sorted(before.keys() | after.keys()), benchmark=True)
            log = journal.Journal(root, before, "task", config)
            log.intent("call", "bash", {}, 1)
            log.outcome(after, result(), tool_us=31)
            with patch.object(journal, "publish", side_effect=AssertionError):
                saved = journal.recover(root, write_patch=False)
            self.assertIsNone(saved["patch_path"])
            self.assertFalse((root / "recovered.patch").exists())
            self.assertEqual(saved["patch_sha256"], journal.recover(root)["patch_sha256"])
            self.assertEqual(
                json.loads((root / "events.jsonl").read_text().splitlines()[-1])["tool_us"], 31
            )

    def test_bad_metadata(self):
        header = struct.pack("<4sIQQQ", b"GGUF", 3, 0, 1, 1) + b"k"
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "bad.gguf"
            for fmt, args in [
                ("I", (13,)),
                ("IIQ", (9, 13, 0)),
                ("IQ", (8, 2)),
                ("IIQ", (9, 4, 2)),
                ("IIQQ", (9, 8, 1, 1)),
                ("I", (12,)),
            ]:
                p.write_bytes(header + struct.pack("<" + fmt, *args))
                with self.assertRaises(ValueError):
                    gguf.metadata(p)

    def test_public_check_retains_both_streams(self):
        runner = Mock()
        runner.run.return_value = (
            dict(code=127, timeout=False, stdout="x" * 1500, stderr="warning", omitted=0),
            {},
        )
        row = interventions.public_check(
            runner, {}, "P1", 60, lambda: 0, 1, Mock(), result(), lambda _: 1
        )
        self.assertEqual(row["public_check"]["status"], "fail")
        self.assertIn("x" * 1500 + "\nwarning", row["content"])
        self.assertEqual(row["content"].count("x"), 1500)
        self.assertFalse(row["truncated"])
