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
