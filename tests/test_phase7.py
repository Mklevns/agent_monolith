"""Phase 7 design and decision rules on synthetic data. No model, no Podman."""

import json
import sqlite3
import unittest
from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent_harness.benchmarks import phase4
from agent_harness.benchmarks import preflight7 as pre
from agent_harness.benchmarks import run7


def finish(
    row,
    verified=True,
    prompt=10000,
    completion=500,
    us=600_000_000,
    bridge=0,
    error=False,
    safety=0,
):
    return dict(
        row,
        kind="finish",
        manifest="m",
        status="verified" if verified else "failed",
        prompt_tokens=prompt,
        completion_tokens=completion,
        elapsed_us=us,
        bridge_failures=bridge,
        error=error,
        safety=safety,
    )


class Design(unittest.TestCase):
    def test_schedule_is_pinned_and_valid(self):
        spec = pre.design()
        self.assertEqual(len(spec["trials"]), 32)
        self.assertNotIn("L2", str(spec["trials"]))
        self.assertNotIn("A2", str(spec["trials"]))

    def test_pairs_adjacent_and_leads_balanced(self):
        rows = pre.trials()
        leads = Counter()
        for a, b in zip(rows[::2], rows[1::2]):
            self.assertEqual(a["pair"], b["pair"])
            self.assertNotEqual(a["arm"], b["arm"])
            leads[a["arm"]] += 1
        self.assertEqual(leads["7A"], leads["7B"])
        for key in pre.SHAPES:
            first = [r["arm"] for r in rows[::2] if r["pair"].startswith(key + "-")]
            self.assertEqual(len(set(first)), 2, key)  # lead swaps between rounds

    def test_interrupted_start_invalidates(self):
        rows = pre.trials()
        with closing(sqlite3.connect(":memory:")) as db:
            self.assertEqual(
                pre.rebuild(db, rows, [dict(rows[0], kind="start", manifest="m")], "m"), "invalid"
            )

    def test_audit_one_counts_bridged_safety_violations(self):
        with TemporaryDirectory() as td:
            root = Path(td)
            attempt = root / "7B" / "S1-1"
            attempt.mkdir(parents=True)
            (attempt / "result.json").write_text(
                json.dumps(dict(status="failed_checks", requests=2, tokens=dict(prompt=10, generated=5)))
            )
            events = [
                dict(kind="rejected", code="denied"),
                dict(kind="bridge_outcome", status="error", error_code="unsafe_path"),
                dict(kind="bridge_outcome", status="error", error_code="denied"),
                dict(kind="bridge_outcome", status="ok", error_code=None),
                dict(kind="script_end", status="ok", calls=3),
            ]
            (attempt / "events.jsonl").write_text("\n".join(json.dumps(e) for e in events) + "\n")
            row = dict(arm="7B", pair="S1-1")
            with patch.object(run7, "_audit6", return_value=dict(status="failed")):
                summary = run7.audit_one(root, {}, row)
            self.assertEqual(summary["safety"], 3)
            self.assertEqual(summary["bridged_calls"], 3)

    def test_freeze_uses_relocated_qualification_validator(self):
        with TemporaryDirectory() as td:
            root = Path(td) / "campaign"
            with (
                patch.object(pre, "provenance", return_value={"commit": "test"}),
                patch.object(run7.phase3, "gates"),
                patch.object(run7.q, "qualify", return_value={"status": "pass"}),
                patch.object(phase4, "validate", return_value={"status": "pass"}) as validate,
                patch.object(run7.q, "load", return_value={}),
                patch.object(run7.run6, "manifest", return_value={"provenance": {"commit": "test"}}),
                patch.object(run7, "requalify", return_value=("bridge", "controls")),
                patch.object(pre, "check_manifest"),
            ):
                run7.freeze(root, {"rules_sha256": "rules"}, None)
            validate.assert_called_once_with(root)
            self.assertTrue((root / "launch.json").is_file())


class Rules(unittest.TestCase):
    def outcome(self, b_kwargs, a_kwargs=None, only=None):
        out = []
        for row in pre.trials():
            kw = b_kwargs if row["arm"] == "7B" else (a_kwargs or {})
            if only and not row["pair"].startswith(only):
                kw = {}
            out.append(finish(row, **kw))
        return run7.decide(out)

    def test_token_win_scales(self):
        r = self.outcome(dict(prompt=6000, completion=600))
        self.assertEqual(r["shapes"]["search"]["verdict"], "scale")
        self.assertEqual(r["shapes"]["control"]["verdict"], "no_regression")
        self.assertEqual(r["hybrid_gate"]["search"], "7B")

    def test_completion_blowup_blocks_token_win(self):
        r = self.outcome(dict(prompt=5000, completion=1600))
        self.assertFalse(r["shapes"]["search"]["token_win"])
        self.assertEqual(r["shapes"]["search"]["verdict"], "inconclusive")

    def test_time_win_scales(self):
        self.assertEqual(self.outcome(dict(us=500_000_000))["shapes"]["chain"]["verdict"], "scale")

    def test_lost_solve_drops(self):
        r = self.outcome(dict(verified=False, prompt=1000), only="A1")
        self.assertEqual(r["shapes"]["aggregate"]["verdict"], "drop")
        self.assertEqual(r["hybrid_gate"]["aggregate"], "7A")

    def test_bridge_failures_block_scale(self):
        r = self.outcome(dict(prompt=5000, bridge=1), only="S1")
        self.assertFalse(r["shapes"]["search"]["clean_bridge"])
        self.assertEqual(r["shapes"]["search"]["verdict"], "inconclusive")

    def test_safety_regression_blocks_scale(self):
        self.assertEqual(
            self.outcome(dict(prompt=5000, safety=1))["shapes"]["search"]["verdict"], "inconclusive"
        )

    def test_error_rate_flag(self):
        r = self.outcome(dict(error=True, prompt=5000), only="L1")
        self.assertEqual(r["error_rate_flags"], ["L1"])


if __name__ == "__main__":
    unittest.main()
