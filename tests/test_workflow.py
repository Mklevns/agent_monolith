import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from agent_harness import cli, journal
from agent_harness import snapshot as git
from agent_harness.common import encoded, sha


class Workflow(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        self.repo.mkdir()
        git.init(self.repo)
        self.base = {"src/a": [False, "old\n"]}
        git.materialize(self.repo, self.base)
        (self.repo / "src/.env").write_text("excluded")
        self.rev = git.commit(self.repo)
        self.root = Path(tmp.name) / "attempt"

    def test_select(self):
        args = SimpleNamespace(
            repo=self.repo,
            commit="HEAD",
            file=None,
            read_only=None,
            dir=["src"],
            glob=["src/*"],
            read_only_glob=[],
            read_only_dir=[],
            create=["b"],
        )
        self.assertEqual(cli.selection(args)[:2], (self.rev, self.base))
        args.read_only_dir = ["src"]
        with self.assertRaisesRegex(RuntimeError, "overlapping"):
            cli.selection(args)
        args.read_only_dir = []
        with patch.object(cli, "MAX_FILES", 1), self.assertRaisesRegex(RuntimeError, "too many"):
            cli.selection(args)

    def attempt(self, status="verified"):
        config = dict(
            initial=git.manifest(self.base),
            commit=self.rev,
            allowed=["src/a"],
            editable=["src/a"],
            require_teardown=True,
        )
        j = journal.Journal(self.root, self.base, "task", config)
        after = {"src/a": [False, "new\n"]}
        j.intent("1", "edit_file", {}, 1)
        j.outcome(after, dict(status="ok"), tool_us=0)
        info = journal.patch_info(self.root, self.base, after, config["allowed"])
        j.event("terminal", status=status, patch_sha256=info["patch_sha256"], tokens={})
        journal.store(
            self.root / "result.json",
            dict(
                info,
                status=status,
                verification={},
                config_hash=sha(encoded(config)),
                teardown_complete=True,
            ),
        )
        return SimpleNamespace(
            directory=self.root, repo=self.repo, check=True, allow_unverified=False
        )

    def test_apply(self):
        args = self.attempt()
        self.root.chmod(0o500)
        self.addCleanup(self.root.chmod, 0o700)
        cli.execute(
            SimpleNamespace(directory=self.root, action="recover", no_write=True), self.root
        )
        self.assertFalse((self.root / "recovered.patch").exists())
        cli.apply_attempt(args)
        self.assertEqual((self.repo / "src/a").read_text(), "old\n")
        args.check = False
        cli.apply_attempt(args)
        self.assertEqual((self.repo / "src/a").read_text(), "new\n")
        with self.assertRaises(ValueError):
            cli.apply_attempt(args)
        git.commit(self.repo)
        with self.assertRaisesRegex(ValueError, "HEAD"):
            cli.apply_attempt(args)

    def test_unverified_and_tamper(self):
        args = self.attempt("unverified")
        with self.assertRaisesRegex(RuntimeError, "unverified"):
            cli.apply_attempt(args)
        args.allow_unverified = True
        cli.apply_attempt(args)
        (self.root / "changes.patch").write_bytes(b"bad")
        with self.assertRaisesRegex(RuntimeError, "digest"):
            cli.apply_attempt(args)
        with (self.root / "events.jsonl").open("ab") as f:
            f.write(b"{")
        with self.assertRaisesRegex(RuntimeError, "unknown_execution_state"):
            cli.apply_attempt(args)

    def test_rebuild(self):
        from agent_harness import runtime

        archive = self.repo / "phase2.tar"
        archive.write_bytes(b"old")

        def build(path):
            path.write_bytes(b"new")
            return sha(b"new")

        with patch.object(runtime, "build", side_effect=build) as mock:
            with self.assertRaisesRegex(RuntimeError, "pin mismatch"):
                runtime.rebuild_image(archive, "a" * 64)
            self.assertEqual(archive.read_bytes(), b"old")
            runtime.rebuild_image(archive)
            runtime.rebuild_image(archive)
            self.assertEqual(mock.call_count, 3)
            self.assertEqual(archive.read_bytes(), b"new")
            self.assertTrue(archive.with_suffix(".helpers.json").exists())

    def test_progress_and_check(self):
        import json
        from contextlib import redirect_stderr, redirect_stdout
        from io import StringIO

        from test_phase3 import BASE, CFG, DONE, Grader, Model, call

        from agent_harness import agent, interventions

        cfg = dict(CFG, check="private check")
        self.assertNotIn("private check", interventions.prompt("task", cfg))
        cfg["share_check"] = True
        model = Model([call(1), DONE])
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            report = agent.attempt(
                self.root, Grader(), model, BASE, "task", cfg, on_event=cli.show_progress
            )
            cli.emit(report, True)
        self.assertIn("read_file", err.getvalue())
        self.assertEqual(len(out.getvalue().splitlines()), 1)
        self.assertEqual(json.loads(out.getvalue())["requests"], 2)
        self.assertEqual(str(model.requests[1]["messages"]).count("private check"), 1)

    def test_budgets(self):
        import json

        from test_phase3 import BASE, CFG, Grader, call

        from agent_harness import agent, driver, runtime

        args = SimpleNamespace(
            ctx=8192, max_tokens=512, threads=3, max_requests=1, timeout=45, repo=self.repo
        )
        options = runtime.production_options(args)
        flags = driver.flags_for(Path("x"), options["ctx"], False, threads=options["threads"])
        self.assertEqual(
            (flags[flags.index("-t") + 1], flags[flags.index("-c") + 1]), ("3", "8192")
        )
        cfg = dict(CFG, production=options, context=8192, generate=512, max_requests=1, seconds=45)

        def model(op, body):
            if op == "tokenize":
                return {"tokens": []}
            self.assertEqual(body["max_tokens"], 512)
            if op == "count":
                return dict(input_tokens=850)
            return dict(choices=[call(1)], usage=dict(prompt_tokens=850, completion_tokens=5))

        report = agent.attempt(self.root, Grader(), model, BASE, "task", cfg)
        self.assertEqual(report["requests"], 1)
        self.assertEqual(report["status"], "budget_exhausted")
        self.assertEqual(json.loads((self.root / "manifest.json").read_text())["config"], cfg)
        for key, value in (
            ("ctx", 2048),
            ("max_tokens", 8192),
            ("timeout", 29),
            ("threads", 129),
            ("max_requests", 0),
        ):
            with patch.object(args, key, value), self.assertRaises(RuntimeError):
                runtime.production_options(args)
