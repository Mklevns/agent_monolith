import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_harness.benchmarks import preflight6 as p


class Preflight(unittest.TestCase):
    def setUp(self):
        self.rows = p.design()["trials"]
        self.events = []
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        for r in self.rows:
            self.events.extend(
                [
                    dict(r, kind="start", manifest="m"),
                    dict(r, kind="finish", manifest="m", status="verified"),
                ]
            )

    def run_index(self, events):
        return p.rebuild(self.db, self.rows, events, "m")

    def test_schema(self):
        for k in ("stage", "trial_id", "ordinal", "pair_key", "control_trial"):
            spec = p.design()
            spec["trials"][0][k] = 1
            with self.assertRaises(ValueError):
                p.validate(spec)

    def test_drift(self):
        for change in (
            lambda s: s["trials"].pop(),
            lambda s: s["trials"].reverse(),
            lambda s: s["trials"].__setitem__(1, s["trials"][0]),
            lambda s: s["arms"]["5B"].update(feature=None),
            lambda s: s["reference_settings"].update(seed=0),
        ):
            spec = p.design()
            change(spec)
            with self.assertRaises(ValueError):
                p.validate(spec)

    def test_holdout_veto(self):
        self.assertEqual(self.run_index(self.events), "complete")
        self.assertTrue(p.holdout_ok(p.pairs(self.db)))
        self.db.execute(
            "UPDATE attempts SET status='failed' WHERE arm='5A' AND holdout=0 AND pair LIKE '%-1'"
        )
        self.db.execute(
            "UPDATE attempts SET status='failed' WHERE arm='5B' AND pair IN ('P5-1','R5-1')"
        )
        self.assertFalse(p.holdout_ok(p.pairs(self.db)))

    def test_pause_after_33(self):
        self.assertEqual(self.run_index(self.events[:66]), "paused")
        with self.assertRaises(ValueError):
            p.pairs(self.db)

    def test_crash_34(self):
        self.assertEqual(self.run_index(self.events[:67]), "invalid")
        self.assertEqual(
            self.db.execute("SELECT status FROM attempts WHERE sequence=34").fetchone()[0],
            "interrupted",
        )

    def test_retry(self):
        with self.assertRaises(ValueError):
            self.run_index(self.events[:67] + self.events[66:])

    def test_wrong_manifest(self):
        self.events[3]["manifest"] = "other"
        with self.assertRaises(ValueError):
            self.run_index(self.events)

    @patch("agent_harness.benchmarks.preflight6.provenance", return_value={"commit": "test"})
    def test_manifest(self, _):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "manifest.json"
            m = dict(
                provenance={"commit": "test"},
                settings=p.design()["reference_settings"],
                arms=p.ARMS,
            )
            for key in ("runtime", "qualification", "executable", "environment"):
                m[key + "_sha256"] = "a" * 64
            path.write_text(json.dumps(m))
            with self.assertRaises(ValueError):
                p.check_manifest(path)
            path.chmod(0o444)
            p.check_manifest(path)
            path.chmod(0o600)
            m["provenance"]["commit"] = "other"
            path.write_text(json.dumps(m))
            path.chmod(0o444)
            with self.assertRaises(ValueError):
                p.check_manifest(path)


HOST = dict(rootfs_sha256="a" * 64, driver_sha256="b" * 64, grader="c" * 64)


RECORDED = dict(
    driver_sha256="415f745567d7e8084f84a06142b4410bcc31264890664ba941b7b4ad2ae47f46",
    grader="df945ad1dbc0e09bb0faa65d1d5d4841024cd1ac5dd79ed54d6338dbdbf3b3df",
    rootfs_sha256="887cf98c0c072db79729c84b2b47de7f5c48839a17505485ee9d781c05bf1b66",
)


class HostPins(unittest.TestCase):
    def test_committed_schedule_is_pinned_and_keeps_history(self):
        spec = p.design()
        self.assertEqual(spec["host_pins"], "pinned")
        p.require_pinned(spec)
        for key, value in RECORDED.items():
            self.assertEqual(spec["reference_settings"][key], value, key)
        self.assertEqual(
            spec["superseded_host_values"],
            dict(
                rootfs_sha256="9bb0b92b9baf6f9aa33bfb7ef595a20e7b327bc2d9aae190f0b22850cf416b50",
                driver_sha256="60de057ca18ec5248b20ad333936354d1c9a21a5cd37a3d0a6a4a0fab747555f",
                grader="5b11d643c747ae340a590f64ab88b00cacd3f67e6e9bce2ee2085115774b5637",
            ),
        )
        pending = p.with_host_pins(spec, None)
        p.validate(pending)
        self.assertTrue(all(pending["reference_settings"][k] is None for k in p.HOST_KEYS))
        with self.assertRaises(ValueError):
            p.require_pinned(pending)

    def test_pinning_changes_only_host_keys(self):
        spec = p.with_host_pins(p.design(), None)
        pinned = p.with_host_pins(spec, HOST)
        p.validate(pinned)
        p.require_pinned(pinned)
        for key, value in spec["reference_settings"].items():
            self.assertEqual(pinned["reference_settings"][key], HOST.get(key, value))
        self.assertNotEqual(pinned["config_sha256"], spec["config_sha256"])
        self.assertEqual(pinned["trials"], spec["trials"])

    def test_bad_pins(self):
        spec = p.with_host_pins(p.design(), None)
        for pins in (dict(HOST, grader="x"), {"grader": "c" * 64}):
            with self.assertRaises(ValueError):
                p.with_host_pins(spec, pins)
        spec["host_pins"] = "pinned"
        with self.assertRaises(ValueError):
            p.validate(spec)
