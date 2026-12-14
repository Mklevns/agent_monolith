import argparse
import json
import os
import struct
import tempfile
import unittest
from contextlib import chdir, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from test_phase2 import FixtureRunner

from agent_harness import gguf, inside, interventions, journal, sandbox, snapshot
from agent_harness.benchmarks import benchmark, phase4, phase5, qualification
from agent_harness.benchmarks.phase2 import choice
from agent_harness.output import Capture, Logs, result


class VerificationRunner(FixtureRunner):
    run = sandbox.Runner.run


class Correctness(unittest.TestCase):
    def test_public_cli_does_not_require_parent(self):
        with (
            patch.object(qualification, "load", side_effect=AssertionError),
            redirect_stdout(StringIO()),
        ):
            for phase in (phase4, phase5):
                with self.assertRaises(SystemExit) as end:
                    phase.main(["--help"])
                self.assertEqual(end.exception.code, 0)
                self.assertEqual(phase.main(["plan"]), 0)
            with patch("agent_harness.benchmarks.metrics.audit", return_value={"status": "pass"}):
                self.assertEqual(phase4.main(["audit", "suite"]), 0)
            with patch.object(phase5, "checkcopy"), patch.object(phase5, "details"):
                self.assertEqual(phase5.main(["audit", "--suite", "suite"]), 0)
            path = Path(__file__)
            self.assertEqual(
                qualification.resolve_model(path, argparse.ArgumentParser()), path.resolve()
            )

    def test_child_status_is_not_transport_status(self):
        runner = VerificationRunner()
        for cmd in ("exit 125", "exit 126", "exit 127", "sleep 4"):
            with self.subTest(cmd=cmd):
                case = dict(hidden={}, command=cmd, expected="")
                verdict = benchmark.check(runner, case, {}, 1, lambda: 0)
                self.assertEqual(verdict["status"], "failed_checks")
                row = verdict["checks"][0]
                self.assertEqual(row["timeout"], cmd == "sleep 4")
                self.assertEqual(row["exit_code"], None if row["timeout"] else int(cmd[-3:]))

    def test_transport_errors_still_raise(self):
        runner = VerificationRunner()
        for code, timeout in ((125, False), (126, False), (127, False), (0, True), (0, False)):
            ok = dict(code=0, timeout=False, stdout="", stderr="", omitted=0, seconds=0.01)
            with patch.object(
                runner, "pod", side_effect=[ok, dict(ok, code=code, timeout=timeout)]
            ):
                with self.assertRaises(RuntimeError):
                    runner.run({}, set(), ["/usr/bin/true"])

    def test_build_artifacts_pruned(self):
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            self.assertEqual(inside.SKIP, snapshot.SKIP)
            Path("target").mkdir()
            Path("target/a").touch()
            os.link("target/a", "target/b")
            Path("target/c").symlink_to("a")
            self.assertEqual(inside.collect(set()), {})
            Path("bad").symlink_to("target/a")
            with self.assertRaises(ValueError):
                inside.collect({"bad"})
            Path("bad").unlink()
            Path("realdir").mkdir()
            Path("build").symlink_to("realdir")
            with self.assertRaisesRegex(ValueError, "link"):
                inside.collect(set())
            Path("build").unlink()
            Path(".agent_notes.md").symlink_to("target/a")
            with self.assertRaisesRegex(ValueError, "link"):
                inside.collect(set())

    def test_nested_skipped_entries_checked_before_pruning(self):
        with tempfile.TemporaryDirectory() as tmp, chdir(tmp):
            Path("src").mkdir()
            Path("target").mkdir()
            Path("target/artifact").touch()
            for name in sorted(inside.SKIP):
                path = Path("src", name)
                for kind in ("dangling", "hardlink", "fifo"):
                    with self.subTest(name=name, kind=kind):
                        if kind == "dangling":
                            path.symlink_to("missing")
                        elif kind == "hardlink":
                            os.link("target/artifact", path)
                        else:
                            os.mkfifo(path)
                        with self.assertRaisesRegex(ValueError, "link or special file"):
                            inside.collect(set())
                        path.unlink()

    def test_late_stream_retains_prefix_and_suffix(self):
        for first in (1, 2):
            for late_size in (2049, 4096, 4097, 80000):
                with self.subTest(first=first, late_size=late_size):
                    cap = Capture(Logs(per_call=sandbox.LOG_LIMIT))
                    early = b"early" + b"a" * 80000 + b"done"
                    late = b"late" + b"b" * (late_size - 8) + b"fail"
                    for kind, body in ((first, early), (3 - first, late)):
                        for pos in range(0, len(body), 1001):
                            chunk = body[pos : pos + 1001]
                            frame = struct.pack(">BI", kind, len(chunk)) + chunk
                            cap.feed(frame[:3])
                            cap.feed(frame[3:])
                    stdout, stderr, omitted = sandbox.bounded_streams(cap)
                    streams = (stdout, stderr)
                    self.assertEqual(len(stdout) + len(stderr), sandbox.LOG_LIMIT)
                    self.assertEqual(omitted, len(early) + late_size - sandbox.LOG_LIMIT)
                    self.assertTrue(streams[first - 1].startswith(b"early"))
                    self.assertTrue(streams[first - 1].endswith(b"done"))
                    recovered = streams[2 - first]
                    if late_size <= 4096:
                        self.assertEqual(recovered, late)
                    else:
                        self.assertEqual(recovered, late[:2043] + b"\n...\n" + late[-2048:])

    def test_verification_preserves_head_and_tail(self):
        capture = Capture(Logs(per_call=sandbox.LOG_LIMIT))
        head = b"START\n" + b"a" * 80000 + b"\nFAILED test_tail_marker\n"
        for offset in range(0, len(head), 16384):
            chunk = head[offset : offset + 16384]
            capture.feed(struct.pack(">BI", 1, len(chunk)) + chunk)
        err = b"stderr diagnostic after stdout overflow\n"
        capture.feed(struct.pack(">BI", 2, len(err)) + err)
        capture.feed(struct.pack(">BIi", 3, 4, 1))
        stdout, stderr, omitted = sandbox.bounded_streams(capture)
        self.assertEqual(len(stdout) + len(stderr), sandbox.LOG_LIMIT)
        self.assertEqual(omitted, len(head) + len(err) - sandbox.LOG_LIMIT)
        self.assertTrue(stdout.startswith(b"START\n"))
        self.assertIn(b"FAILED test_tail_marker", stdout)
        self.assertEqual(stderr, err)

    def test_stderr_starts_just_before_log_limit(self):
        capture = Capture(Logs(per_call=sandbox.LOG_LIMIT))
        for kind, chunk in [(1, b"a" * 32768), (1, b"b" * 32767), (2, b"failure details\n")]:
            capture.feed(struct.pack(">BI", kind, len(chunk)) + chunk)
        stdout, stderr, omitted = sandbox.bounded_streams(capture)
        self.assertEqual(stderr, b"failure details\n")
        self.assertEqual(len(stdout) + len(stderr), sandbox.LOG_LIMIT)
        self.assertEqual(omitted, len(stderr) - 1)

    def test_notes_session_enforces_deadline(self):
        session = interventions.NotesSession(
            FixtureRunner(), {"a": [False, "ok"]}, {"a"}, deadline=10.0, clock=lambda: 10.0
        )
        row = json.loads(
            session.dispatch(choice(1, "write_file", path=interventions.NOTE, content="note"))
        )
        self.assertEqual(row["error_code"], "budget_exhausted")
        self.assertIsNone(session.note)

    def test_notes_share_command_budget_boundary(self):
        clock = Mock(return_value=9.0)
        session = interventions.NotesSession(FixtureRunner(), {}, set(), deadline=10.0, clock=clock)
        note = interventions.NOTE
        session.dispatch(choice(1, "write_file", path=note, content="original"))
        self.assertEqual(session.note, "original")
        clock.return_value = 9.01
        for i, (tool, args) in enumerate(
            [
                ("read_file", {"start": 1, "end": 1}),
                ("edit_file", {"old": "original", "new": "changed"}),
                ("write_file", {"content": "changed"}),
            ],
            2,
        ):
            row = json.loads(session.dispatch(choice(i, tool, path=note, **args)))
            self.assertEqual(row["error_code"], "budget_exhausted")
            self.assertEqual(session.note, "original")

    def test_rebuild_skips_short_payloads(self):
        from agent_harness.benchmarks.probes import scripted, user

        messages = [user("keep")]
        for i in range(8):
            msg = scripted(0)
            msg["tool_calls"][0]["id"] = f"c{i}"
            content = "short error message 30 chars!" if i == 0 else "y" * 500
            messages.extend([msg, dict(role="tool", tool_call_id=f"c{i}", content=content)])
        base_size = len(json.dumps(messages))
        self.assertEqual(
            interventions.rebuild(messages, lambda m: len(json.dumps(m)), base_size), messages
        )
        # Target allows keeping message 0 untouched while stubbing message 1.
        reduced = interventions.rebuild(messages, lambda m: len(json.dumps(m)), base_size - 200)
        self.assertEqual(reduced[2]["content"], "short error message 30 chars!")
        self.assertTrue(reduced[4]["content"].startswith("[old result "))

    def test_snapshot_head_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            snapshot.init(repo)
            snapshot.materialize(repo, {"a.txt": [False, "hi\n"]})
            rev = snapshot.commit(repo)
            meta = repo / ".git"
            self.assertEqual(snapshot.head_commit(meta), rev)
            # Packed-refs fallback when loose ref is absent.
            (meta / "packed-refs").write_text(f"# pack-refs\n{rev} refs/heads/main\n")
            (meta / "refs/heads/main").unlink()
            self.assertEqual(snapshot.head_commit(meta), rev)
            # Detached HEAD.
            (meta / "HEAD").write_text(rev + "\n")
            self.assertEqual(snapshot.head_commit(meta), rev)
            # Symlinked HEAD rejected.
            (meta / "HEAD").unlink()
            (meta / "HEAD").symlink_to("packed-refs")
            with self.assertRaisesRegex(ValueError, "linked HEAD"):
                snapshot.head_commit(meta)

    def test_symbolic_branch_ignores_local_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            tree = {"a.txt": [False, "hi\n"]}
            snapshot.init(repo)
            snapshot.materialize(repo, tree)
            rev = snapshot.commit(repo)
            meta = repo / ".git"
            (meta / "HEAD").write_text("ref: refs/heads/alias\n")
            alias = meta / "refs/heads/alias"
            alias.write_text("ref: refs/heads/main\n")
            (meta / "config").write_text("[invalid config\n")
            self.assertEqual(snapshot.snapshot(repo, rev, set(tree)), tree)
            (meta / "refs/heads/main").unlink()
            (meta / "packed-refs").write_bytes(
                b"0" * 40 + b" refs/heads/other-\xff\n" + rev.encode() + b" refs/heads/main\n"
            )
            self.assertEqual(snapshot.snapshot(repo, rev, set(tree)), tree)
            alias.write_text("ref: refs/heads/alias\n")
            self.assertIsNone(snapshot.head_commit(meta))

    def test_linked_reference_components_rejected(self):
        for name in ("refs", "refs/heads", "refs/heads/main", "packed-refs"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                meta = Path(tmp)
                (meta / "HEAD").write_text("ref: refs/heads/main\n")
                path = meta / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.symlink_to("missing")
                with self.assertRaisesRegex(ValueError, "linked"):
                    snapshot.head_commit(meta)

    def test_reftable_fallback_requires_real_listing(self):
        with tempfile.TemporaryDirectory() as tmp:
            meta = Path(tmp) / ".git"
            table = meta / "reftable"
            table.mkdir(parents=True)
            (meta / "HEAD").write_text("ref: refs/heads/.invalid\n")
            listing = table / "tables.list"
            listing.symlink_to(meta / "HEAD")
            with patch.object(snapshot, "git", return_value=b"a" * 40) as git:
                self.assertIsNone(snapshot.head_commit(meta))
                git.assert_not_called()
                listing.unlink()
                listing.touch()
                self.assertEqual(snapshot.head_commit(meta), "a" * 40)
                git.assert_called_once_with(meta.parent, "rev-parse", "--verify", "HEAD")

    def test_unresolved_files_head_avoids_local_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            snapshot.init(repo)
            snapshot.materialize(repo, {"a.txt": [False, "hi\n"]})
            rev = snapshot.commit(repo)
            (repo / ".git/refs/heads/main").unlink()
            with patch.object(snapshot, "git", wraps=snapshot.git) as git:
                with self.assertRaisesRegex(ValueError, "unresolved HEAD"):
                    snapshot.snapshot(repo, rev, {"a.txt"})
                self.assertFalse(any(call.args[0] == repo for call in git.call_args_list))

    def test_recover_without_publishing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "run"
            before = {"a/b/c": [False, "text"], "a/b/d": [True, "other"]}
            after = {"a": [False, "file"]}
            config = dict(allowed=sorted(before.keys() | after.keys()), benchmark=True)
            log = journal.Journal(root, before, "task", config)
            log.intent("call", "bash", {}, 1)
            log.outcome(after, result(), tool_us=31)
            with patch.object(journal, "publish", side_effect=AssertionError):
                saved = journal.recover(root, write_patch=False)
            self.assertIsNone(saved["patch_path"])
            self.assertFalse((root / "recovered.patch").exists())
            self.assertEqual(saved["patch_sha256"], journal.recover(root)["patch_sha256"])
            self.assertEqual(
                json.loads((root / "events.jsonl").read_text().splitlines()[-1])["tool_us"], 31
            )

    def test_bad_metadata(self):
        header = struct.pack("<4sIQQQ", b"GGUF", 3, 0, 1, 1) + b"k"
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "bad.gguf"
            for fmt, args in [
                ("I", (13,)),
                ("IIQ", (9, 13, 0)),
                ("IQ", (8, 2)),
                ("IIQ", (9, 4, 2)),
                ("IIQQ", (9, 8, 1, 1)),
                ("I", (12,)),
            ]:
                p.write_bytes(header + struct.pack("<" + fmt, *args))
                with self.assertRaises(ValueError):
                    gguf.metadata(p)

    def test_public_check_retains_both_streams(self):
        runner = Mock()
        runner.run.return_value = (
            dict(code=127, timeout=False, stdout="x" * 1500, stderr="warning", omitted=0),
            {},
        )
        row = interventions.public_check(
            runner, {}, "P1", 60, lambda: 0, 1, Mock(), result(), lambda _: 1
        )
        self.assertEqual(row["public_check"]["status"], "fail")
        self.assertIn("x" * 1500 + "\nwarning", row["content"])
        self.assertEqual(row["content"].count("x"), 1500)
        self.assertFalse(row["truncated"])
