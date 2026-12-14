"""Evaluation runner: task sets, manifest fields, summaries, comparison and the transcript seal."""

import json
import tempfile
import unittest
from pathlib import Path

import test_phase3
from test_phase3 import BASE, CFG, DONE, call, edit

from agent_harness.agent import finish_report
from agent_harness.benchmarks import evals
from agent_harness.common import encoded, sha


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value if isinstance(value, str) else json.dumps(value))


def fake_run(
    root, name, results, *, tier="dev", rounds=1, created="2026-12-14T10:00:00Z", image="i1"
):
    """A run directory shaped like `eval run` output, without a model."""
    out = root / name
    tasks = sorted({tag.rsplit("-", 1)[0] for tag in results})
    task_rows = [dict(id=t, fixture_hash="f" + t, grader_hash="g" + t) for t in tasks]
    write(
        out / "manifest.json",
        dict(
            schema=1,
            run_id=name,
            cycle_id=None,
            created=created,
            harness=dict(commit="c-" + name, tree="t", dirty=False, source_hash="s"),
            image=dict(rootfs_sha256=image, image_id="x", helpers={}, verified_by="test"),
            model=dict(sha256="m", driver_sha256="d"),
            sampling=dict(temperature=0, seed=42),
            task_set=dict(
                id="s",
                tier=tier,
                manifest_sha256=sha(encoded(task_rows)),
                tasks=task_rows,
                rounds=rounds,
            ),
            sealed=tier in evals.SEALED,
        ),
    )
    for tag, fields in results.items():
        d = out / "attempts" / tag
        result = dict(
            status="verified",
            generation_status="final",
            stop_reason="all independent checks passed",
            requests=10,
            last_change_request=4,
            elapsed_s=20.0,
            tokens=dict(prompt=1000, generated=100),
            teardown_complete=True,
        )
        result.update(fields)
        write(d / "result.json", result)
        blob = "a" * 64
        write(d / "blobs" / blob, {"path": "x.py"})
        row = "b" * 64
        write(d / "blobs" / row, {"status": "error", "error_code": "no_match", "content": "nope"})
        events = [
            dict(kind="intent", request=1, tool="read_file", arguments=blob, call_id="c1"),
            dict(
                kind="outcome",
                call_id="c1",
                status="error",
                error_code="no_match",
                result_sha256=row,
            ),
            dict(kind="rejected", request=2, code="denied", message=blob),
        ]
        write(d / "events.jsonl", "\n".join(json.dumps(e) for e in events) + "\n")
    return out


class Sets(unittest.TestCase):
    def test_dev_core_loads(self):
        spec, cases = evals.load_set("dev-core")
        self.assertEqual(spec["tier"], "dev")
        self.assertEqual(list(cases), ["P1", "P2", "P3", "P4", "R1", "R2", "R3", "R4"])
        self.assertIn("Only edit", cases["R3"]["task"])

    def test_frozen_sets_refuse_changes_and_blind_sets_must_be_frozen(self):
        _, cases = evals.load_set("dev-core")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            folder = root / "cases"
            write(folder / "T1.json", cases["P1"])
            base = dict(id="blind", tier="holdout", tasks=["T1"], directory=str(folder))
            write(root / "blind.json", base)
            with self.assertRaisesRegex(RuntimeError, "must be frozen"):
                evals.load_set("blind", root)
            write(root / "blind.json", dict(base, frozen={"T1": sha(encoded(cases["P1"]))}))
            spec, loaded = evals.load_set("blind", root)
            self.assertEqual(loaded["T1"], cases["P1"])
            write(folder / "T1.json", dict(cases["P1"], task="changed"))
            with self.assertRaisesRegex(RuntimeError, "changed after it was frozen"):
                evals.load_set("blind", root)
            write(root / "blind.json", dict(base, id="other"))
            with self.assertRaisesRegex(RuntimeError, "header"):
                evals.load_set("blind", root)

    def test_registry_identities(self):
        _, cases = evals.load_set("dev-core")
        entry = evals.registry({"P1": cases["P1"]})["P1"]
        self.assertEqual(entry["fixture_hash"], sha(encoded(cases["P1"])))
        self.assertEqual(len(entry["commit"]), 40)
        self.assertEqual(entry["editable"], sorted(cases["P1"]["fix"]))


class Result(unittest.TestCase):
    def test_stop_classes_and_clean(self):
        def done(**fields):
            return finish_report(dict(status="verified", requests=10, **fields))

        self.assertEqual(done(generation_status="final")["stop_class"], "final")
        r = done(generation_status="budget_exhausted", generation_reason="generation request limit")
        self.assertEqual((r["stop_class"], r["clean"]), ("request_limit", True))
        self.assertEqual(
            done(generation_status="stalled", generation_reason="x")["stop_class"], "harness_stop"
        )
        r = finish_report(dict(status="budget_exhausted", stop_reason="wall deadline", requests=3))
        self.assertEqual((r["stop_class"], r["clean"]), ("deadline", False))
        r = finish_report(dict(status="infrastructure_error", stop_reason="boom", requests=0))
        self.assertEqual(r["stop_class"], "infrastructure")
        r = done(generation_status="final", loop_breaker_used=True, last_change_request=4)
        self.assertEqual((r["clean"], r["requests_after_last_change"]), (False, 6))
        self.assertEqual(
            r["loop_breaker"], dict(detected=0, mutations=0, fallbacks=[], stopped=False)
        )


class Attempt(unittest.TestCase):
    setUp = test_phase3.Gates.setUp
    play = test_phase3.Gates.play

    def test_result_and_journal_carry_the_new_fields(self):
        r = self.play([call(1), edit(2), call(3), DONE], CFG, BASE)
        saved = json.loads((self.out / "result.json").read_text())
        for report in (r, saved):
            self.assertEqual(report["last_change_request"], 2)
            self.assertEqual(report["requests_after_last_change"], 2)
            self.assertEqual((report["stop_class"], report["clean"]), ("final", True))
            self.assertFalse(report["loop_breaker_used"])
        requests = [e for e in self.events if e["kind"] == "request"]
        self.assertEqual({(e["temperature"], e["seed"]) for e in requests}, {(0, 42)})


class Summary(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)

    def test_pass_rate_and_clean_pass_rate(self):
        out = fake_run(
            self.root,
            "a",
            {
                "P1-1": {},
                "P2-1": dict(
                    loop_breaker_used=True,
                    loop_breaker=dict(
                        detected=2,
                        mutations=1,
                        fallbacks=[dict(request=7, temperature=0.4, seed=43)],
                        stopped=False,
                    ),
                ),
                "R1-1": dict(status="failed_checks"),
                "R2-1": dict(
                    status="verified",
                    generation_status="stalled",
                    generation_reason="three malformed replies",
                ),
            },
        )
        s = evals.summarize(out)
        self.assertTrue(s["complete"])
        self.assertEqual((s["verified"], s["pass_rate"]), (3, 0.75))
        self.assertEqual((s["clean_verified"], s["clean_pass_rate"]), (2, 0.5))
        self.assertEqual(s["final_answers"], 3)
        self.assertEqual(s["stops"], {"three malformed replies": 1})
        self.assertEqual(s["loop_breaker"]["attempts_with_fallback"], 1)
        self.assertEqual(s["loop_breaker"]["fallback_requests"], 1)
        self.assertEqual(s["requests_after_last_change"], 24)
        self.assertEqual(s["tool_errors"], {"no_match": 4, "rejected:denied": 4})
        self.assertEqual(s["per_task"]["P2"], dict(attempts=1, verified=1, clean=0))
        text = evals.render(s)
        self.assertIn("pass rate        3/4  75.0%", text)
        self.assertIn("clean pass rate  2/4  50.0%", text)

    def test_incomplete_run_is_flagged(self):
        out = fake_run(self.root, "a", {"P1-1": {}}, rounds=2)
        s = evals.summarize(out)
        self.assertFalse(s["complete"])
        self.assertIn("INCOMPLETE 1/2", evals.render(s))

    def test_compare_pairs_attempts_and_flags_unlike_runs(self):
        a = fake_run(self.root, "a", {"P1-1": {}, "P2-1": dict(status="stalled")})
        b = fake_run(
            self.root,
            "b",
            {"P1-1": dict(status="failed_checks"), "P2-1": {}},
            created="2026-12-15T10:00:00Z",
            image="i2",
        )
        c = evals.compare(a, b)
        self.assertEqual((c["gains"], c["losses"]), (["P2-1"], ["P1-1"]))
        self.assertEqual(c["cautions"], ["image differs", "date differs"])
        self.assertEqual(c["metrics"]["verified"], [1, 1])
        self.assertEqual(c["per_task"], {"P1": [1, 0], "P2": [0, 1]})
        other = fake_run(self.root, "c", {"Z9-1": {}})
        with self.assertRaisesRegex(RuntimeError, "different task sets"):
            evals.compare(a, other)


class Seal(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)

    def test_dev_transcripts_are_open(self):
        out = fake_run(self.root, "dev", {"P1-1": {}})
        text = evals.transcript(out, "P1-1")
        self.assertIn("read_file", text)
        self.assertIn("REJECTED denied", text)

    def test_sealed_transcripts_need_a_recorded_decision(self):
        out = fake_run(self.root, "blind", {"H1-1": {}}, tier="holdout")
        with self.assertRaisesRegex(PermissionError, "sealed run"):
            evals.transcript(out, "H1-1")
        self.assertTrue(evals.summarize(out)["sealed"])
        (record,) = evals.decide("go", [out], "cycle-1", "ship it")
        self.assertEqual((record["verdict"], record["cycle_id"]), ("go", "cycle-1"))
        self.assertEqual(json.loads((out / "decision.json").read_text()), record)
        self.assertIn("read_file", evals.transcript(out, "H1-1"))
        with self.assertRaisesRegex(RuntimeError, "already recorded"):
            evals.decide("no-go", [out], "cycle-1", "")

    def test_decide_refuses_incomplete_runs_and_writes_nothing(self):
        done = fake_run(self.root, "one", {"H1-1": {}}, tier="holdout")
        partial = fake_run(self.root, "two", {"H1-1": {}}, tier="holdout", rounds=2)
        with self.assertRaisesRegex(RuntimeError, "incomplete"):
            evals.decide("go", [done, partial], "cycle-1", "")
        self.assertIsNone(evals.decision(done))

    def test_cli_exit_codes(self):
        import argparse
        import contextlib
        import io

        parser = argparse.ArgumentParser()
        evals.configure(parser)
        out = fake_run(self.root, "blind", {"H1-1": {}}, tier="holdout")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = evals.cli(parser.parse_args(["show", str(out), "H1-1"]), parser)
            ok = evals.cli(parser.parse_args(["summary", str(out)]), parser)
        self.assertEqual((code, ok), (2, 0))
        self.assertIn("sealed run", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
