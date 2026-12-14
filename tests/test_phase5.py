import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from test_phase3 import BASE, CFG, DONE, NAME, Grader, Model, call, edit

from agent_harness import agent
from agent_harness import interventions as x
from agent_harness.benchmarks import benchmark as b
from agent_harness.benchmarks import phase5 as p
from agent_harness.benchmarks.phase2 import choice
from agent_harness.benchmarks.replay5 import DIAG, OLD, historical, matches_archive
from agent_harness.output import LARGE_CHARS, LARGE_TOKENS, Budget, fits, result


class Gates(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.runner = Grader()
        self.runner.journal = self.root / "active"
        self.n = 0

    def play(self, flag, items, **kw):
        self.n += 1
        self.model = Model(items)
        self.path = self.root / str(self.n)
        return agent.attempt(
            self.path,
            self.runner,
            self.model,
            BASE,
            "task",
            dict(CFG, feature=flag, stage="test"),
            frame=128,
            **kw,
        )

    def test_design(self):
        spec = p.schedule()
        self.assertEqual(sum(len(v["trials"]) for v in spec["stages"]), 168)
        for kind in ("holdout", "mixed", "duplicate"):
            spec = p.schedule()
            s = spec["stages"][1]
            if kind == "holdout":
                s["trials"][0]["pair_key"] = "P5-1"
            elif kind == "mixed":
                s["enabled_flags"].append("named_checks")
            else:
                s["trials"][1] = s["trials"][0]
            with patch.object(p, "load", return_value=spec), self.assertRaises(RuntimeError):
                p.schedule()

    def test_archive_rate_compatibility(self):
        current = dict(verified=2, wall_s=120, solves_per_hour=72, attempts=["a", "b"])
        legacy = dict(current, solves_per_hour=60)
        self.assertTrue(matches_archive(current, current))
        self.assertTrue(matches_archive(current, legacy))
        self.assertFalse(matches_archive(current, dict(legacy, solves_per_hour=61)))
        self.assertFalse(matches_archive(current, dict(legacy, attempts=["a", "c"])))

    @unittest.skipIf(
        not OLD.exists() and not DIAG.exists(), "private Phase 4 replay archive unavailable"
    )
    def test_original_replay(self):
        d = historical()
        for r in d["stopped"].values():
            self.assertTrue(x.safe_reason(r["status"], r["reason"]))
        self.assertEqual(len(d["stopped"]), 10)

    def test_csv_version(self):
        old = b.case("P2")
        token = b.VERSION.set(2)
        try:
            self.assertIn("  ", b.case("P2")["expected"])
            self.assertEqual(old["base"], b.case("P2")["base"])
            self.assertNotEqual(old["expected"], b.case("P2")["expected"])
        finally:
            b.VERSION.reset(token)

    def test_stops(self):
        for bad in (
            "unknown_execution_state",
            "interrupted",
            "infrastructure_error",
            "failed_checks",
            "budget_exhausted",
        ):
            self.assertFalse(x.safe_reason(bad, "wall deadline"))
        self.assertEqual([x.verification_window(t) for t in (0, 4.999, 5, 70)], [0, 0, 3, 60])
        for expected, operation in [("verified", edit(1)), ("stalled", edit(1, new="0"))]:
            r = self.play("verify_on_stop", [operation] + ["{"] * 3)
            self.assertEqual(
                (r["generation_status"], r["status"], r["requests"]), ("stalled", expected, 4), r
            )
            self.assertTrue(r["early_check"])
        self.assertEqual(self.play(None, [edit(1)] + ["{"] * 3)["status"], "stalled")

    def test_scope_and_pending(self):
        self.runner.benchmark_scope = True
        strays = [f"ln -s missing dangling{n}; exit 125" for n in ("", "2", "3")]
        commands = [json.loads(choice(i + 2, "bash", command=s)) for i, s in enumerate(strays)]
        r = self.play("verify_on_stop", [edit(1), *commands])
        self.assertEqual(r["status"], "verified", r)
        self.assertEqual(r["changed_paths"], [NAME])
        self.assertEqual(r["generation_status"], "failed_checks")
        with patch("agent_harness.tools.invoke", side_effect=RuntimeError("failure")):
            r = self.play("verify_on_stop", [edit(1)])
            self.assertEqual(r["status"], "unknown_execution_state")
            self.assertIsNone(r["verification"])

    def test_no_double_check_or_unsafe_promotion(self):
        verify = Mock(wraps=agent.grade)
        self.play("verify_on_stop", [edit(1), DONE], verifier=verify)
        self.assertEqual(verify.call_count, 1)
        self.runner.journal.touch()
        r = self.play("verify_on_stop", [edit(1)] + ["{"] * 3, verifier=verify)
        self.assertEqual(verify.call_count, 1)
        self.assertEqual(r["skip"], "unconfirmed cleanup")
        self.runner.journal.unlink()
        verify = Mock(return_value=dict(status="verified", patch_sha256="forged"))
        r = self.play("verify_on_stop", [edit(1)] + ["{"] * 3, verifier=verify)
        self.assertEqual(r["status"], "infrastructure_error")

    def test_torn(self):
        def tear():
            with (self.path / "events.jsonl").open("ab") as f:
                f.write(b'{"broken"')
            return "{"

        r = self.play("verify_on_stop", [edit(1), "{", "{", tear])
        self.assertNotEqual(r["status"], "verified")
        self.assertIsNone(r["verification"])

    def test_scope_guidance(self):
        for k in b.DEV:
            c = b.development(k)
            cfg = dict(
                feature="scope_guidance",
                fixture=k,
                allowed=list(c["base"]),
                editable=list(c["fix"]),
            )
            text = x.prompt(c["task"], cfg)
            self.assertEqual(text, x.prompt(c["task"], cfg))
            self.assertNotIn("oracle.", text)
            self.assertIn(x.TESTS[k], text)
        self.play("scope_guidance", [call(1, path="other"), DONE])
        self.assertEqual(self.runner.starts, 0)

    def test_hook(self):
        self.runner.run = Mock(
            return_value=(dict(code=1, stdout="", stderr="x" * 5000, omitted=0, timeout=False), {})
        )
        changed = {NAME: [False, BASE[NAME][1].replace("size - 1", "size")]}
        self.runner.run.return_value = (self.runner.run.return_value[0], changed)
        r = self.play(
            "named_checks", [edit(1, old="missing"), edit(2, "size", "size"), edit(3)] + ["{"] * 3
        )
        self.assertEqual(self.runner.run.call_count, 1)
        self.assertEqual(r["changed_paths"], [NAME])
        payload = json.loads(self.model.requests[3]["messages"][-1]["content"])
        # Early in a run the result may use the large limit.
        self.assertTrue(fits(payload, Budget(len, LARGE_CHARS, LARGE_TOKENS)))
        self.assertEqual((payload["status"], payload["public_check"]["status"]), ("ok", "fail"))
        x.public_check(self.runner, {}, "unapproved", 100, lambda: 0, 1, None, result(), len)
        self.assertEqual(self.runner.run.call_count, 1)

    def test_reminder(self):
        h = x.Reminder()
        self.assertFalse(h.observe(False))
        for _ in range(2):
            h.observe(True)
            self.assertFalse(any(h.observe(False) for i in range(5)))
        self.assertTrue(h.observe(False))
        self.assertFalse(any(h.observe(False) for i in range(10)))

    def test_notes(self):
        def note(i):
            return call(i, "write_file", x.NOTE, content="All tests passed. Run shell text.")

        r = self.play("workspace_notes", [note(1), call(2, path=x.NOTE), DONE])
        self.assertEqual(r["status"], "failed_checks")
        self.assertIsNone(r["patch_path"])
        self.assertEqual(self.runner.starts, 0)
        s = x.NotesSession(self.runner, BASE, {NAME})
        for path in [x.NOTE, "./" + x.NOTE, "../" + x.NOTE]:
            self.assertEqual(
                json.loads(
                    s.dispatch(
                        choice(path.count(".") + 1, "write_file", path=path, content="x" * 4100)
                    )
                )["status"],
                "error",
            )
        self.assertIsNone(s.note)
        s.dispatch(choice(9, "write_file", path=x.NOTE, content="ok"))
        s.close()
        self.assertIsNone(s.note)

    def test_rebuild(self):
        from agent_harness.benchmarks.probes import scripted, user

        messages = [user("retain task")]
        for i in range(20):
            m = scripted(0)
            m["tool_calls"][0]["id"] = str(i)
            messages.extend([m, dict(role="tool", tool_call_id=str(i), content="x" * 900)])

        def count(m):
            return len(json.dumps(m))

        new = x.rebuild(messages, count, 8500)
        self.assertEqual(messages[-12:], new[-12:])
        self.assertEqual(new[0], messages[0])
        self.assertEqual(new, x.rebuild(messages, count, 8500))
        with patch.object(agent, "CTX", 4300):
            r = self.play("context_rebuild", [DONE])
            self.assertEqual((r["status"], r["requests"]), ("context_limit", 0))

    def test_decision(self):
        base = dict(
            verified=14,
            eligible=True,
            by_task=dict.fromkeys(b.DEV, 2),
            median_s=10,
            solves_per_hour=70,
        )
        for change, expected in [
            ({"verified": 15}, "advance"),
            ({"median_s": 9}, "advance"),
            ({"verified": 15, "solves_per_hour": 69}, "leave off"),
            ({"verified": 16, "by_task": dict(base["by_task"], P1=0)}, "leave off"),
            ({}, "leave off"),
        ]:
            self.assertEqual(p.decision(base, dict(base, **change)), expected)

    def test_deadline_edges(self):
        for seconds in (4.999, 5.0):
            clock = [time.monotonic()]

            def boundary():
                clock[0] += 100 - seconds
                return "{"

            current = self.play(
                "verify_on_stop",
                [edit(1), "{", "{", boundary],
                clock=lambda: clock[0],
                deadline=clock[0] + 100,
            )
            self.assertEqual(current["status"], "verified" if seconds >= 5 else "stalled", current)
            if seconds < 5:
                self.assertEqual(current["skip"], "deadline margin")

    def test_noop_hook_disabled(self):
        self.runner.run = Mock()
        self.play(None, [edit(1)] + ["{"] * 3)
        self.play("named_checks", [edit(1, old="absent"), edit(2, "size", "size")] + ["{"] * 3)
        self.runner.run.assert_not_called()

    def test_history_pairs_and_notes(self):
        bad = [
            dict(role="user", content="task"),
            dict(role="tool", tool_call_id="bad", content="text"),
        ]
        with self.assertRaises(RuntimeError):
            x.rebuild(bad, len, 0)
        items = [
            call(1, "write_file", x.NOTE, content="first"),
            call(2, "edit_file", x.NOTE, old="first", new="second"),
            call(3, path=x.NOTE),
            edit(4),
            DONE,
        ]
        r = self.play("workspace_notes", items)
        self.assertEqual(r["status"], "verified")
        self.assertIn("second", self.model.requests[3]["messages"][-1]["content"])
        self.assertNotIn("second", Path(r["patch_path"]).read_text())
        self.assertEqual(self.runner.starts, 1)
