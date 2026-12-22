"""Scripted M3 acceptance. No model-controlled commands run on the host."""

import json
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from test_phase2 import FixtureRunner

from agent_harness import agent, cli, journal, runtime, verify
from agent_harness.benchmarks import phase3
from agent_harness.benchmarks.fixtures import CASES
from agent_harness.benchmarks.phase2 import choice
from agent_harness.tools import Session

DONE = dict(finish_reason="stop", message=dict(role="assistant", content="All tests passed!"))
NAME, SRC, FIX = CASES["P1"][:3]
BASE = {NAME: [False, SRC]}
CFG = dict(allowed=[NAME], editable=[NAME], fixture="P1")


def call(i, tool="read_file", path=NAME, **kw):
    return json.loads(choice(i, tool, path=path, **kw))


def edit(i, old=FIX[0], new=FIX[1]):
    return call(i, "edit_file", old=old, new=new)


class Model:
    def __init__(self, items, count=800):
        self.items = iter(items)
        self.count = count
        self.requests = []

    def __call__(self, op, body):
        if op == "count":
            self.last = body
            return {"input_tokens": self.count}
        if op == "tokenize":
            return {"tokens": [0] * len(body["content"])}
        assert op == "chat" and self.last == body and body["max_tokens"] == 2048
        self.requests.append(body)
        value = next(self.items)
        if callable(value):
            return value()
        if isinstance(value, str):
            return value
        return dict(choices=[value], usage=dict(prompt_tokens=self.count, completion_tokens=10))


class Grader(FixtureRunner):
    """Compare to fixed reference bytes, never invoke candidate code in scripted tests."""

    def run(self, tree, allowed, argv, timeout):
        self.graded = tree
        key = "P1" if NAME in tree else "R1"
        name, src, fix, harness = CASES[key][:4]
        assert tree["check.py" if key == "P1" else "check.rs"] == [False, harness]
        ok = tree[name] == [False, src.replace(*fix)]
        return dict(
            timeout=False,
            seconds=0.01,
            code=0 if ok else 1,
            omitted=0,
            stdout=key + " OK" if ok else "",
            stderr="",
        ), tree


class Gates(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.runner = Grader()
        self.i = 0

    def play(self, items, config=CFG, base=BASE, count=800, **kw):
        self.i += 1
        self.out = self.root / str(self.i)
        self.model = Model(items, count)
        r = agent.attempt(self.out, self.runner, self.model, base, "fix", config, frame=128, **kw)
        self.events = [json.loads(s) for s in (self.out / "events.jsonl").read_text().splitlines()]
        return r

    def test_p1_exchange(self):
        r = self.play([call(1), edit(2), DONE])
        self.assertEqual(r["status"], "verified", r)
        self.assertEqual(r["patch_sha256"], r["verification"]["patch_sha256"])
        self.assertEqual(
            [e["kind"] for e in self.events],
            "begin request intent outcome request intent outcome request final terminal".split(),
        )
        for a, b in ((2, 3), (5, 6)):
            self.assertEqual(self.events[a]["call_id"], self.events[b]["call_id"])
        messages = self.model.requests[-1]["messages"]
        self.assertEqual(
            [m["role"] for m in messages], "system user assistant tool assistant tool".split()
        )
        self.assertEqual(messages[-1]["tool_call_id"], "m2-2")
        self.assertNotIn("check.py", BASE)
        self.assertEqual(journal.recover(self.out)["patch_sha256"], r["patch_sha256"])

    def test_journal_keeps_call_text_host_only(self):
        self.play([call(1, "read_file", path="secret.py"), call(2), edit(3), DONE])
        blobs = self.out / "blobs"
        rejected = next(e for e in self.events if e["kind"] == "rejected")
        self.assertEqual(rejected["code"], "denied")
        message = json.loads((blobs / rejected["message"]).read_text())
        self.assertIn("secret.py", message["tool_calls"][0]["function"]["arguments"])
        intent = next(e for e in self.events if e["kind"] == "intent")
        self.assertIn("path", json.loads((blobs / intent["arguments"]).read_text()))

    def test_r1_exchange(self):
        name, src, fix = CASES["R1"][:3]
        r = self.play(
            [call(1, "edit_file", path=name, old=fix[0], new=fix[1]), DONE],
            dict(allowed=[name], editable=[name], fixture="R1"),
            {name: [False, src]},
        )
        self.assertEqual(r["status"], "verified", r)

    def test_malformed(self):
        multi = edit(1)
        multi["message"]["tool_calls"] *= 2
        dup = edit(1)
        dup["message"]["tool_calls"][0]["function"]["arguments"] = (
            '{"old":"a","old":"a","new":"b","path":"page.py"}'
        )
        for bad in [
            "{",
            '{"choices":[],"choices":[]}',
            multi,
            dup,
            dict(edit(1), finish_reason="length"),
            dict(edit(1), finish_reason="stop"),
            dict(DONE, unexpected=True),
            dict(DONE, message=dict(role="assistant", content="<tool_call>")),
        ]:
            r = self.play([bad, DONE])
            self.assertEqual(r["requests"], 2, r)
            self.assertEqual([e["kind"] for e in self.events].count("rejected"), 1)
            self.assertFalse(any(e["kind"] == "intent" for e in self.events))
        self.assertEqual(self.runner.starts, 0)
        r = self.play([call(1), edit(1), DONE])
        self.assertEqual(self.runner.starts, 0)
        self.assertIsNone(r["patch_path"])
        self.assertEqual(self.play(["{"] * 3)["status"], "stalled")

    def test_crash_after_write(self):
        orig = journal.Journal.outcome

        def crash(log, tree, row, *, tool_us):
            if "new" in tree:
                log.checkpoint(tree)
                raise OSError("fault before recording outcome")
            orig(log, tree, row, tool_us=tool_us)

        with patch.object(journal.Journal, "outcome", crash):
            r = self.play(
                [edit(1), call(2, "write_file", "new", content="abc")],
                dict(allowed=[NAME, "new"], editable=[NAME, "new"]),
            )
        self.assertEqual(r["status"], "unknown_execution_state")
        for i in range(2):
            rec = journal.recover(self.out)
            self.assertEqual(rec["status"], "unknown_execution_state")
            self.assertEqual(rec["changed_paths"], [NAME])
            self.assertEqual(len(rec["unconfirmed_checkpoints"]), 1)
        self.assertEqual(self.runner.starts, 2)

    def test_intent_io_failure(self):
        with patch.object(journal.Journal, "intent", side_effect=OSError("disk")):
            self.assertEqual(self.play([edit(1)])["status"], "infrastructure_error")
        self.assertEqual(self.runner.starts, 0)

    def test_torn_and_corrupt(self):
        self.play([edit(1), DONE])
        p = self.out / "events.jsonl"
        p.write_bytes(p.read_bytes()[:-4])
        self.assertEqual(journal.recover(self.out)["status"], "unknown_execution_state")
        p.write_bytes(p.read_bytes().replace(b'"seq":0', b'"seq":8'))
        with self.assertRaises(ValueError):
            journal.recover(self.out)
        self.play([DONE])
        next((self.out / "trees").iterdir()).write_bytes(b"{}")
        with self.assertRaises(ValueError):
            journal.recover(self.out)

    def test_strikes_and_reset(self):
        def bad(i):
            return edit(i, "impossible")

        # This test is about the strike rules, so identical calls must reach them.
        config = dict(allowed=[NAME, "other"], editable=[NAME], loop_breaker=dict(enabled=False))
        r = self.play(
            [bad(1), call(2, path="other"), bad(3), bad(4)],
            config,
            {**BASE, "other": [False, "ok"]},
        )
        self.assertEqual(r["status"], "stalled", r)
        self.assertIn("unique", self.model.requests[-1]["messages"][-1]["content"])
        off = dict(CFG, loop_breaker=dict(enabled=False))
        self.assertEqual(
            self.play([bad(1), bad(2), edit(3), bad(4), DONE], off)["status"], "verified"
        )
        self.assertEqual(
            self.play([bad(1), bad(2), edit(3, "size", "size"), bad(4)], off)["status"], "stalled"
        )

    def test_bash_failure_normalization(self):
        b = agent.Breaker()

        def fail(i):
            return b.observe(
                "bash",
                dict(command="pytest"),
                dict(
                    status="nonzero_exit",
                    exit_code=1,
                    content=f"test_one call_{i} /tmp/f{i} failed after {i}ms",
                ),
            )

        self.assertIsNone(fail(1))
        self.assertTrue(fail(2))
        b.observe("bash", dict(command="pytest"), dict(status="ok"))
        self.assertIsNone(fail(3))

    def test_global_limit(self):
        names = [f"missing{i}" for i in range(15)]
        r = self.play(
            [call(i, path=names[i % 15]) for i in range(31)],
            dict(allowed=[NAME, *names], editable=[], loop_breaker=dict(enabled=False)),
        )
        self.assertEqual((r["status"], len(self.model.requests)), ("budget_exhausted", 30))

    def test_clock_with_tools(self):
        r = self.play([call(1), edit(2), DONE], clock=lambda: 0)
        self.assertEqual(r["status"], "verified", r)
        self.assertEqual(self.runner.starts, 1)

    def test_clock(self):
        now = [0]

        def expire():
            now[0] = 1201
            return {}

        r = self.play([expire], clock=lambda: now[0])
        self.assertEqual(
            (r["status"], r["requests"], self.runner.starts), ("budget_exhausted", 1, 0)
        )

    def test_context_and_mismatch(self):
        self.assertEqual(self.play([DONE], count=29008 - 128)["requests"], 1)
        r = self.play([edit(1)], count=29008 - 127)
        self.assertEqual((r["status"], len(self.model.requests)), ("context_limit", 0))
        r = self.play(
            [lambda: dict(choices=[edit(1)], usage=dict(prompt_tokens=1, completion_tokens=3))]
        )
        self.assertEqual(r["status"], "infrastructure_error")
        self.assertEqual(self.runner.starts, 0)

    def test_false_claim_and_patch_integrity(self):
        self.assertEqual(self.play([DONE])["status"], "failed_checks")
        r = self.play([edit(1, new="0"), DONE])
        self.assertEqual(r["status"], "failed_checks", r)
        Path(r["patch_path"]).write_bytes(b"wrong")
        with self.assertRaisesRegex(ValueError, "digest"):
            verify.grade(self.runner, BASE, BASE, r, CFG, time.monotonic() + 5)
        self.assertEqual(
            self.play([edit(1), DONE], dict(allowed=[NAME], editable=[NAME]))["status"],
            "unverified",
        )

    def test_read_only(self):
        s = Session(self.runner, BASE, [NAME], editable=[])
        self.assertEqual(
            json.loads(s.dispatch(json.dumps(edit(1))))["error_code"], "protected_path"
        )
        with patch.object(s, "execute", return_value=({"status": "ok"}, {})):
            self.assertEqual(
                json.loads(s.dispatch(choice(2, "bash", command="true")))["error_code"],
                "protected_path",
            )
        self.assertEqual(s.tree, BASE)
        self.assertEqual(self.runner.starts, 0)

    def test_cli_statuses(self):
        for status, code in zip(
            (
                "verified",
                "failed_checks",
                "unverified",
                "budget_exhausted",
                "stalled",
                "context_limit",
                "unknown_execution_state",
                "infrastructure_error",
                "interrupted",
            ),
            (0, 1, 2, 3, 4, 5, 6, 7, 130),
        ):
            buf = StringIO()
            with (
                patch.object(cli, "execute", return_value={"status": status}),
                redirect_stdout(buf),
            ):
                self.assertEqual(cli.main(["recover", "none", "--json"]), code)
            self.assertEqual(json.loads(buf.getvalue()), {"status": status})
            self.assertEqual(len(buf.getvalue().splitlines()), 1)

    def test_six(self):
        controls = {k: dict(commit=k) for k in CASES}
        self.runner.journal = self.root / "active"
        for winners, expected in ((2, "verified"), (1, "failed_checks")):
            results = [
                dict(status="verified" if i < winners else "failed_checks", stop_reason="done")
                for i in range(6)
            ]
            with (
                patch.object(phase3, "one", side_effect=results) as one,
                redirect_stderr(StringIO()),
            ):
                r = phase3.batch(self.root, self.runner, None, {}, controls)
            self.assertEqual(r["status"], expected)
            self.assertEqual(
                [x.args[1] for x in one.call_args_list],
                ["P1-1", "R1-1", "P1-2", "R1-2", "P1-3", "R1-3"],
            )
            self.assertEqual(len({a["baseline_hash"] for a in r["attempts"]}), 1)

    def test_graded_batch_with_scripted_driver(self):
        from contextlib import contextmanager

        @contextmanager
        def launch(root, tag, model, deadline, config):
            name, _, fix = CASES[config["fixture"]][:3]
            yield Model(
                [call(1, path=name), call(2, "edit_file", path=name, old=fix[0], new=fix[1]), DONE]
            )

        controls = {k: dict(commit=k) for k in CASES}
        self.runner.journal = self.root / "active"
        with patch.object(runtime, "fresh_model", launch), redirect_stderr(StringIO()):
            report = phase3.batch(self.root, self.runner, None, {}, controls)
        self.assertEqual(report["verified_total"], 6, report)
        for row in report["attempts"]:
            out = Path(row["evidence_dir"])
            self.assertEqual(journal.recover(out)["status"], "verified")
            (out / "result.json").unlink()
            self.assertEqual(journal.recover(out)["status"], "infrastructure_error")

    def production_stop(self, check):
        from argparse import Namespace
        from contextlib import nullcontext

        runner = self.runner
        runner.journal = self.root / "active"
        runner.lock = lambda: nullcontext()
        calls = []

        def grade(tree, allowed, argv, timeout):
            calls.append(argv)
            self.assertEqual(tree[NAME][1], SRC.replace(*FIX))
            return dict(timeout=False, seconds=0.01, code=0, omitted=0, stdout="", stderr=""), tree

        runner.run = grade
        model = self.root / "test.gguf"
        model.touch()
        args = Namespace(
            action="run",
            repo=self.root / "src",
            task="fix",
            model=model,
            file=[NAME],
            read_only=[],
            create=[],
            commit="a" * 40,
            check=check,
        )
        profile = dict(source_revision=runtime.source_hash())
        # A link cannot be saved. Distinct commands, so the loop breaker stays out of it.
        strays = [f"ln -s missing dangling{n}; exit 125" for n in ("", "2", "3")]
        # The run continues after a discarded shell snapshot and stops on the third.
        driver = Model(
            [edit(1), *(json.loads(choice(i + 2, "bash", command=s)) for i, s in enumerate(strays))]
        )
        root = self.root / "evidence"
        with (
            patch.object(cli, "Runner", return_value=runner),
            patch.object(cli, "preflight", return_value=profile),
            patch.object(cli, "snapshot", return_value=BASE),
            patch.object(runtime, "fresh_model", return_value=nullcontext(driver)),
            redirect_stderr(StringIO()),
        ):
            result = cli.execute(args, root)
        self.assertNotIn("feature", profile)
        self.assertTrue(runner.benchmark_scope)
        cfg = json.loads((root / "attempt/manifest.json").read_text())["config"]
        self.assertEqual((cfg["feature"], cfg["stage"]), ("verify_on_stop", "5B"))
        self.assertEqual(result["generation_reason"], "shell workspace violated snapshot policy")
        self.assertEqual(len(driver.requests), 4)
        return result, calls

    def test_production_stop(self):
        result, calls = self.production_stop("true")
        self.assertEqual(result["status"], "verified", result)
        self.assertEqual([argv[-1] for argv in calls], ["true"])
        self.assertTrue(result["early_check"])
        self.assertEqual(result["patch_sha256"], result["verification"]["patch_sha256"])

    def test_production_no_check(self):
        result, calls = self.production_stop(None)
        self.assertEqual((result["status"], result["skip"]), ("failed_checks", "no grader"))
        self.assertFalse(calls)

    def test_smoke_safe_stop(self):
        from contextlib import nullcontext

        def launch(root, tag, model, deadline, config):
            name, _, fix = CASES[config["fixture"]][:3]
            self.assertEqual(config["feature"], "verify_on_stop")
            return nullcontext(
                Model([call(1, "edit_file", path=name, old=fix[0], new=fix[1])] + ["{"] * 3)
            )

        self.runner.journal = self.root / "active"
        controls = {k: dict(commit=k) for k in CASES}
        with patch.object(runtime, "fresh_model", launch), redirect_stderr(StringIO()):
            report = phase3.batch(self.root, self.runner, None, {}, controls)
        baseline = json.loads((self.root / "baseline.json").read_text())
        self.assertEqual(report["baseline_hash"], journal.sha(journal.encoded(baseline)))
        self.assertEqual(report["verified_total"], 6, report)
        self.assertTrue(all(r["early_check"] for r in report["attempts"]))

    def test_uncertain_cleanup(self):
        with patch("agent_harness.tools.invoke", side_effect=RuntimeError("cleanup")):
            r = self.play([edit(1), DONE])
        self.assertEqual(r["status"], "unknown_execution_state")
        self.assertEqual(r["requests"], 1)
        self.assertEqual(journal.recover(self.out)["pending_call"], "m2-1")
