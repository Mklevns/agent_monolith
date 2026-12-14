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
