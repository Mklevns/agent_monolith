import contextlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_harness.benchmarks import run6


class ReleaseGates(unittest.TestCase):
    def setUp(self):
        self.rows = [
            dict(r, status="verified", elapsed_us=100) for r in run6.pre.design()["trials"]
        ]
        self.control = next(r for r in self.rows if r["arm"] == "5A")

    def eligible(self):
        return run6.decide(self.rows)["eligible_pending_safety_review"]

    def test_infrastructure_veto(self):
        self.control.update(status="failed")
        self.assertTrue(self.eligible())
        self.control.update(status="infrastructure")
        self.assertFalse(self.eligible())

    def test_latency_threshold(self):
        for r in self.rows:
            if r["arm"] == "5B":
                r["elapsed_us"] = 90
        self.assertTrue(self.eligible())
        self.rows[1]["status"] = "infrastructure"
        self.assertFalse(self.eligible())

    def test_holdout_edge(self):
        for r in self.rows:
            if r["arm"] == "5A" and r["pair"].startswith("P1"):
                r["status"] = "failed"
            if r["arm"] == "5B" and r["pair"] in ("P5-1", "R5-1"):
                r["status"] = "failed"
        self.assertFalse(self.eligible())

    def test_incomplete(self):
        with self.assertRaises(RuntimeError):
            run6.decide(self.rows[:-1])


HOST = dict(rootfs_sha256="a" * 64, driver_sha256="b" * 64, grader="c" * 64)


class HostPins(unittest.TestCase):
    def requalify(self, spec):
        runner = type("R", (), {"benchmark_scope": False})()
        runner.lock = contextlib.nullcontext
        with (
            tempfile.TemporaryDirectory() as td,
            patch.object(run6, "Runner", return_value=runner),
            patch.object(run6.benchmark_image, "build", return_value=HOST["rootfs_sha256"]),
            patch.object(run6.q, "profile") as profile,
            patch.object(run6.q, "identity", return_value=HOST["grader"]),
            patch.object(run6, "digest", return_value=HOST["driver_sha256"]),
        ):
            run6.requalify(Path(td), spec, Path("m.gguf"))
            profile.assert_called_once_with(
                runner, Path("m.gguf"), HOST["rootfs_sha256"], ("driver_sha256",)
            )
            return json.loads((Path(td) / "host_pins.json").read_text())["host_pins"]

    def test_requalify_reports_and_checks(self):
        spec = run6.pre.with_host_pins(run6.pre.design(), None)
        self.assertEqual(self.requalify(spec), HOST)
        self.assertEqual(self.requalify(run6.pre.with_host_pins(spec, HOST)), HOST)
        with self.assertRaises(RuntimeError):
            self.requalify(run6.pre.with_host_pins(spec, dict(HOST, grader="d" * 64)))

    def test_freeze_refuses_pending(self):
        with tempfile.TemporaryDirectory() as td, self.assertRaises(ValueError):
            run6.freeze(Path(td) / "c", run6.pre.with_host_pins(run6.pre.design(), None), None)
