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
        pending = run6.pre.with_host_pins(run6.pre.design(), None)
        self.assertEqual(self.requalify(pending), HOST)
        self.assertEqual(self.requalify(run6.pre.with_host_pins(pending, HOST)), HOST)
        with self.assertRaises(RuntimeError):
            self.requalify(run6.pre.with_host_pins(pending, dict(HOST, grader="d" * 64)))

    def test_freeze_refuses_pending(self):
        pending = run6.pre.with_host_pins(run6.pre.design(), None)
        with tempfile.TemporaryDirectory() as td, self.assertRaises(ValueError):
            run6.freeze(Path(td) / "c", pending, None)

    def test_run_passes_exempt_to_profile(self):
        spec = run6.pre.with_host_pins(run6.pre.design(), HOST)
        live = dict(driver_sha256=HOST["driver_sha256"], rootfs_sha256=HOST["rootfs_sha256"])
        launch = dict(settings=dict(HOST), profile=live)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            runner = type("R", (), {"benchmark_scope": False, "journal": root / "missing.json"})()
            runner.lock = contextlib.nullcontext
            with (
                patch.object(
                    run6.q, "load", side_effect=lambda p: launch if p.name == "launch.json" else []
                ),
                patch.object(run6, "verify_live"),
                patch.object(run6, "index", return_value="paused"),
                patch.object(run6.phase4, "validate"),
                patch.object(run6, "Runner", return_value=runner),
                patch.object(run6.q, "profile", return_value=live) as profile,
                patch.object(run6, "private_temp"),
                patch.object(run6, "pause", True),
            ):
                run6.run(root, spec, Path("m.gguf"), "pin")
            profile.assert_called_once_with(
                runner, Path("m.gguf"), HOST["rootfs_sha256"], run6.EXEMPT
            )
