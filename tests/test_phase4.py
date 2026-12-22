"""M4 accounting and tamper controls, isolated from scored attempts."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing, contextmanager, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from test_phase3 import DONE, Model

from agent_harness import runtime
from agent_harness.benchmarks import benchmark as b
from agent_harness.benchmarks import metrics as m
from agent_harness.benchmarks import phase4 as p
from agent_harness.doctor import digest
from agent_harness.journal import encoded, sha, store


class Gates(unittest.TestCase):
    def test_schedule_is_frozen_and_excludes_holdouts(self):
        self.assertEqual(
            b.SCHEDULE, [f"{t}-{n}" for n in (1, 2, 3) for t in "P1 R1 P2 R2 P3 R3 P4 R4".split()]
        )
        self.assertEqual(len(set(b.SCHEDULE)), 24)
        for task in ("P5", "R5", "P6"):
            with self.assertRaises(RuntimeError):
                b.development(task)
        self.assertEqual(b.plan(), b.plan())

    def test_infrastructure_denominator(self):
        sample = [
            dict(
                status=s,
                task="P1",
                elapsed_us=1000000,
                start_ns=2 * i * 10**9,
                end_ns=(2 * i + 1) * 10**9,
                **dict.fromkeys(
                    "requests prompt generated evaluated cached malformed edit_misses truncations tool_us".split(),
                    0,
                ),
            )
            for i, s in enumerate(("verified", "infrastructure_error", "verified"))
        ]
        r = m.summarize(sample)
        self.assertEqual((r["wall_s"], r["solves_per_hour"]), (5, 2400))
        self.assertEqual(
            (r["verified"], r["attempted"], r["outcomes"]["infrastructure_error"], r["eligible"]),
            (2, 3, 1, False),
        )

    def test_wrong_banner_and_timeout(self):
        c = b.case("P1")
        for code, timeout, expected in [(0, False, "failed_checks"), (0, True, "failed_checks")]:
            runner = Mock()
            runner.run.side_effect = lambda t, *a, **kw: (
                dict(code=code, timeout=timeout, seconds=0.1, omitted=0, stdout="P1 OK", stderr=""),
                t,
            )
            self.assertEqual(
                b.check(runner, c, b.tree(c["base"]), 100, lambda: 0)["status"], expected
            )

    def test_full_synthetic_import(self):
        with tempfile.TemporaryDirectory() as td, redirect_stdout(StringIO()):
            root = Path(td)
            (root / "attempts").mkdir()
            registry = b.plan()
            profile = dict(seed=42)
            stable = dict(schedule=b.SCHEDULE)
            key = sha(encoded(stable))
            store(root / "fixtures.json", registry)
            store(root / "schedule.json", b.SCHEDULE)
            store(
                root / "controls.json",
                {
                    k: {
                        n: dict(status="verified" if n == "reference" else "failed_checks")
                        for n in ("reference", "noop", "broken", "disabled")
                    }
                    for k in b.ALL
                },
            )
            for f in ("preflight.json", "profile.json"):
                store(root / f, {})
            q = dict(
                controls=40,
                hashes={
                    f: digest(root / f)
                    for f in ("controls.json", "fixtures.json", "profile.json", "preflight.json")
                },
            )
            store(root / "qualification.json", q)
            profile["source_revision"] = "synthetic"
            store(
                root / "manifest.json",
                dict(
                    mode="synthetic",
                    suite="test",
                    profile_hash=key,
                    profile=profile,
                    comparison=stable,
                    qualification=sha(encoded(q)),
                    created="test",
                ),
            )
            m.initialize(root)

            @contextmanager
            def fake(*args):
                model = Model([DONE])

                def respond(op, body):
                    value = model(op, body)
                    if op == "chat":
                        value["timings"] = dict(
                            prompt_n=800, cache_n=0, prompt_ms=1, predicted_ms=2
                        )
                        if tag == "P1-1":
                            value["timings"].update(prompt_n=None, cache_n=None)
                    return value

                yield respond

            @contextmanager
            def sample(path):
                samples = [dict(time=1, cards={k: dict(used=10, free=12000) for k in ("0", "1")})]
                yield samples
                store(path / "gpu.json", samples)

            runner = Mock(journal=root / "active", metrics=[])
            done = {}
            with patch.object(p, "monitor", sample), patch.object(runtime, "fresh_model", fake):
                for tag in b.SCHEDULE:
                    row = p.attempt(root, runner, None, profile, tag, registry, key)
                    self.assertEqual(row["status"], "failed_checks")
                    done[tag] = digest(root / "attempts" / tag / "record.json")
                    m.insert(root, tag)
            store(root / "finish.json", dict(records=done, manifest=digest(root / "manifest.json")))
            r = m.audit(root)
            self.assertEqual(
                (r["attempted"], r["totals"]["generated"], r["eligible"]), (24, 240, False)
            )
            with patch.object(m, "reconcile", wraps=m.reconcile) as check:
                self.assertEqual(m.audit(root, True), r)
                check.assert_called_once()
            with self.assertRaises(sqlite3.IntegrityError):
                m.insert(root, "P1-1")
            with self.assertRaises(RuntimeError):
                m.insert(root, "P5-1")
            path = root / "attempts" / "P1-1"
            for f in ("events.jsonl", "gpu.json", "manifest.json"):
                old = (path / f).read_bytes()
                (path / f).write_bytes(b"")
                with self.assertRaises(RuntimeError):
                    m.audit(root)
                (path / f).write_bytes(old)
            with closing(sqlite3.connect(root / "baseline.sqlite")) as db, db:
                db.execute("UPDATE attempts SET generated=0")
            with self.assertRaises(RuntimeError):
                m.audit(root)

    def test_scope_failure_stops_on_third_discard(self):
        from test_phase2 import FixtureRunner
        from test_phase3 import BASE, CFG

        from agent_harness.agent import attempt
        from agent_harness.benchmarks.phase2 import choice
        from agent_harness.journal import recover

        runner = FixtureRunner()
        runner.benchmark_scope = True
        strays = [f"ln -s missing dangling{n}; exit 125" for n in ("", "2", "3")]
        model = Model(
            [json.loads(choice(i + 1, "bash", command=s)) for i, s in enumerate(strays)] + [DONE]
        )
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "discard"
            result = attempt(path, runner, model, BASE, "test", CFG, frame=128)
            self.assertEqual(result["status"], "failed_checks", result)
            self.assertEqual(result["requests"], 3)
            self.assertEqual(result["changed_paths"], [])
            self.assertIsNone(recover(path)["pending_call"])
