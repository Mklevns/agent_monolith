import json
import struct
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

from test_phase2 import FixtureRunner

from agent_harness import cli, inside, sandbox
from agent_harness.benchmarks import live
from agent_harness.benchmarks.phase2 import choice
from agent_harness.output import Capture, Logs
from agent_harness.tools import Session


class ImageCache(unittest.TestCase):
    def test_reuse_prune_and_host_checks(self):
        with tempfile.TemporaryDirectory() as root:
            runner = sandbox.Runner(Path(root))
            archive = Path(root) / "image.tar"
            archive.touch()
            key = sandbox.digest(archive)
            security = dict(rootless=True, selinuxEnabled=True, seccompEnabled=True)
            first, second = "a" * 64, "b" * 64
            present = set()

            def pod(*args, **kwargs):
                result = dict(code=0, timeout=False, omitted=0, stdout="", stderr="")
                if args[0] == "info":
                    result["stdout"] = json.dumps(
                        dict(host=dict(security=security, cgroupVersion="v2"))
                    )
                elif args[0] == "import":
                    result["stdout"] = "sha256:" + (first if not present else second)
                else:
                    self.assertEqual(args[:2], ("image", "exists"))
                    result["code"] = int(args[2] not in present)
                return result

            with (
                patch.object(runner, "pod", side_effect=pod) as calls,
                patch.object(sandbox.os, "getuid", return_value=1000),
                patch.object(Path, "read_text", autospec=True, side_effect=self.read_host),
            ):
                self.assertEqual(runner.prepare(archive), first)
                present.add(first)
                self.assertEqual(runner.prepare(archive, archive_sha=key), first)
                self.assertEqual(runner.image, first)
                self.assertEqual(sum(c.args[0] == "import" for c in calls.call_args_list), 1)
                for field in security:
                    security[field] = False
                    with self.assertRaisesRegex(RuntimeError, "rootless"):
                        runner.prepare(archive, archive_sha=key)
                    security[field] = True
                present.remove(first)
                present.add(second)
                self.assertEqual(runner.prepare(archive), second)
            self.assertEqual(json.loads((runner.state / "images.json").read_text())[key], second)

    original_read = staticmethod(Path.read_text)

    def read_host(self, path, **kwargs):
        if str(path) == "/sys/fs/selinux/enforce":
            return "1"
        return self.original_read(path, **kwargs)


class Commands(unittest.TestCase):
    def test_visible_and_routable(self):
        out = StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit) as end:
            cli.main(["--help"])
        self.assertEqual(end.exception.code, 0)
        for name in (
            "doctor",
            "cpu",
            "gpu",
            "live",
            "phase1",
            "phase2",
            "phase3",
            "phase4",
            "phase5",
            "run",
            "recover",
        ):
            self.assertIn(name, out.getvalue())
            with redirect_stdout(StringIO()), self.assertRaises(SystemExit) as end:
                cli.main([name, "--help"])
            self.assertEqual(end.exception.code, 0)

    def test_run_inputs(self):
        args = [
            "run",
            "--model",
            "demo.gguf",
            "--repo",
            "repo",
            "--commit",
            "a" * 40,
            "--task",
            "fix",
        ]
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as end:
            cli.main(args + ["--create", "only.py"])
        self.assertEqual(end.exception.code, 2)
        with patch.object(cli, "cli", return_value=0) as run:
            self.assertEqual(
                cli.main(args + ["--file", "a", "--read-only", "b", "--create", "c"]), 0
            )
            parsed = run.call_args.args[0]
            self.assertEqual((parsed.file, parsed.read_only, parsed.create), (["a"], ["b"], ["c"]))


class Isolation(unittest.TestCase):
    def test_inspect_seed_requires_every_control(self):
        self.assertEqual(inside.REQUIRED, sandbox.REQUIRED)
        good = dict.fromkeys(sandbox.REQUIRED, True)
        good["mount_issues"] = []
        cases = [dict(good, mount_issues=["unexpected"]), {}, dict(good, extra=True)]
        for field in sandbox.REQUIRED:
            cases.extend(
                [dict(good, **{field: False}), {k: v for k, v in good.items() if k != field}]
            )
        with patch.object(inside, "seed") as seed:
            for checks in cases:
                with patch.object(inside, "inspect", return_value=checks):
                    self.assertEqual(inside.inspect_seed(), checks)
            seed.assert_not_called()
            with patch.object(inside, "inspect", return_value=good):
                self.assertEqual(inside.inspect_seed(), good)
            seed.assert_called_once_with()

    def test_remove_confirmation_and_transport_errors(self):
        with tempfile.TemporaryDirectory() as td:
            runner = sandbox.Runner(Path(td))
            name = "ah-m1-" + "a" * 32
            labels = {"io.agent-harness.phase1": "managed", sandbox.OWNER: runner.owner}
            ok = dict(code=0, timeout=False, omitted=0, stdout=json.dumps(labels), stderr="")
            for code in (0, 1):
                runner.journal.write_text(name)
                runner.pod = Mock(side_effect=[ok, ok, dict(ok, code=code)])
                if code:
                    runner.remove(name)
                else:
                    with self.assertRaisesRegex(RuntimeError, "unconfirmed"):
                        runner.remove(name)
                self.assertEqual(runner.journal.exists(), not code)
                self.assertEqual(
                    [c.args[0] for c in runner.pod.call_args_list], ["container", "rm", "container"]
                )
            runner.journal.write_text(name)
            runner.pod = Mock(return_value=dict(ok, code=125, stderr="transport error"))
            with self.assertRaisesRegex(RuntimeError, "transport error"):
                runner.remove(name)
            self.assertTrue(runner.journal.exists())
            runner.pod.assert_called_once()

    def test_limits(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self.assertFalse(any(inside.cgroup_checks(root).values()))
            limits = {
                "cpu.max": "200000 100000",
                "pids.max": "64",
                "memory.max": str(1024**3),
                "memory.swap.max": "0",
            }
            for key, value in limits.items():
                (root / key).write_text(value)
            self.assertTrue(all(inside.cgroup_checks(root).values()))
            for key in limits:
                (root / key).write_text("max 100000" if key == "cpu.max" else "max")
            self.assertEqual(
                inside.cgroup_checks(root), dict(cpu=False, pids=False, memory=False, swap=False)
            )

    def test_devices(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for name in ("dri", "kvm", "nvidia0", "null"):
                (root / name).touch()
            self.assertCountEqual(
                [p.name for p in inside.forbidden_devices(root)], ["dri", "kvm", "nvidia0"]
            )
        rows = [
            f"1 2 0:3 / {path} rw - tmpfs tmpfs rw".split()
            for path in ("/dev/pts", "/dev/shm", "/dev/dri", "/dev/kvm", "/dev/custom")
        ]
        self.assertEqual(
            [m["unexpected_mount"] for m in inside.mount_issues(rows, False, [])],
            ["/dev/dri", "/dev/kvm", "/dev/custom"],
        )

    def test_reap_under_lock_with_missing_marker(self):
        with tempfile.TemporaryDirectory() as td:
            runner = sandbox.Runner(Path(td))
            own, other, legacy = ["ah-m1-" + c * 32 for c in "abc"]
            listing = f"{own} {runner.owner}\n{other} other\n{legacy} \nnot-harness {runner.owner}"
            runner.pod = Mock(return_value=dict(code=0, timeout=False, omitted=0, stdout=listing))
            runner.remove = Mock()
            with self.assertRaises(RuntimeError):
                runner.reap()
            with runner.lock():
                runner.remove.assert_called_once_with(own)
                self.assertIn("label=" + sandbox.LABEL, runner.pod.call_args.args)
                runner.image = "a" * 64
                self.assertIn(sandbox.OWNER + "=" + runner.owner, runner.launch_args(own, 60))
                with self.assertRaises(BlockingIOError):
                    with sandbox.Runner(Path(td)).lock():
                        self.fail("second lock acquired")
            self.assertFalse(runner._locked)

    def test_marker_does_not_override_another_owner(self):
        with tempfile.TemporaryDirectory() as td:
            runner = sandbox.Runner(Path(td))
            name = "ah-m1-" + "a" * 32
            runner.journal.write_text(name)
            reply = dict(code=0, timeout=False, omitted=0, stdout="")
            labels = {"io.agent-harness.phase1": "managed", sandbox.OWNER: "other"}
            runner.pod = Mock(side_effect=[dict(reply, stdout=json.dumps(labels))])
            with self.assertRaisesRegex(RuntimeError, "unrelated"):
                with runner.lock():
                    self.fail("cross-checkout cleanup")
            self.assertTrue(runner.journal.exists())
            self.assertFalse(any(c.args[0] == "rm" for c in runner.pod.call_args_list))
            del labels[sandbox.OWNER]
            runner.pod = Mock(
                side_effect=[
                    dict(reply, stdout=json.dumps(labels)),
                    reply,
                    dict(reply, code=1),
                    reply,
                ]
            )
            with runner.lock():
                self.assertFalse(runner.journal.exists())

    def test_durable_marker_before_start_and_after_cleanup(self):
        with tempfile.TemporaryDirectory() as td:
            runner = sandbox.Runner(Path(td))
            runner.image = "a" * 64

            def pod(*args, **kwargs):
                if args[0] == "run":
                    self.assertEqual(runner.journal.read_text(), args[args.index("--name") + 1])
                    self.assertGreaterEqual(sync.call_count, 2)
                    raise RuntimeError("startup failed")
                if args[:2] == ("container", "inspect"):
                    return dict(
                        code=125,
                        timeout=False,
                        omitted=0,
                        stdout="",
                        stderr=f'Error: no such container "{args[-1]}"',
                    )
                return dict(code=int(args[0] == "container"), timeout=False, omitted=0, stdout="")

            runner.pod = pod
            with runner.lock(), patch("os.fsync", wraps=sandbox.os.fsync) as sync:
                with self.assertRaisesRegex(RuntimeError, "startup failed"):
                    with runner.container(1, "/host-secret"):
                        self.fail("started")
                self.assertFalse(runner.journal.exists())
                self.assertGreaterEqual(sync.call_count, 3)

    def test_collect_error_is_json(self):
        with tempfile.TemporaryDirectory() as td:
            Path(td, "a").write_bytes(b"\xff")
            r = subprocess.run(
                [sys.executable, "-I", "-B", inside.__file__, "collect"],
                cwd=td,
                input=b'["a"]',
                capture_output=True,
                check=True,
            )
            self.assertEqual(json.loads(r.stdout), {"error": "invalid_snapshot"})
            self.assertEqual(r.stderr, b"")


class Limits(unittest.TestCase):
    def test_log_cap_no_charge(self):
        logs = Logs(per_run=500)
        for _ in range(256):
            logs.save(b"a", True)
        capture = Capture(logs)
        capture.feed(struct.pack(">BI3sBIi", 1, 3, b"abc", 3, 4, 0))
        self.assertEqual(capture.finish(False, 1, 1, False, len)["lost_bytes"], 3)
        self.assertEqual(logs.remaining, 244)

    def test_protected_output_discards_changes_and_keeps_output(self):
        logs = Logs(per_run=10)
        keep = logs.save(b"prior", True)
        s = Session(FixtureRunner(), {"a": [False, "ok"]}, {"a"}, editable=[], logs=logs)

        def invoke(
            runner, tree, allowed, tool, args, timeout, capture, deadline, clock, scratch=None
        ):
            capture.feed(struct.pack(">BI3sBIi", 1, 3, b"abc", 3, 4, 0))
            return dict(timeout=False, seconds=0.01, limit=2), {}

        with patch("agent_harness.tools.invoke", invoke):
            row = json.loads(s.dispatch(choice(1, "bash", command="true")))
        self.assertEqual(row["error_code"], "protected_path")
        self.assertEqual(s.tree, {"a": [False, "ok"]})
        # The command's output is delivered, so its log is retained and charged.
        self.assertIn("read-only files: a.", row["content"])
        self.assertIn("Command output (exit 0):\nabc", row["content"])
        self.assertEqual(logs.remaining, 2)
        self.assertEqual(logs.entries[keep], (b"prior", True))
        self.assertEqual(logs.entries[row["log_id"]], (b"abc", True))

    def test_http_limits(self):
        with patch.object(live.http.client, "HTTPConnection") as connection:
            client = connection.return_value
            response = client.getresponse.return_value
            response.status = 200
            response.length = 0
            valid = b"{}" + b" " * (live.MAX_RESPONSE - 2)
            response.read.return_value = valid
            self.assertEqual(live.call("/props"), {})
            response.read.assert_called_once_with(live.MAX_RESPONSE + 1)
            for raw in (valid + b" ", b'{"a":0,"a":1}', b'{"n":NaN}', b'{"n":Infinity}', b"\xff"):
                response.read.return_value = raw
                with self.assertRaises(ValueError):
                    live.call("/props")
            response.read.return_value = b"{}"
            response.length = 1
            with self.assertRaisesRegex(ValueError, "truncated"):
                live.call("/props")
            self.assertEqual(client.close.call_count, 7)
