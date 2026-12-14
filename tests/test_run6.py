import unittest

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
