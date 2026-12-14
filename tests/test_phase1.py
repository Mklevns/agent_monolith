import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent_harness import sandbox as sb
from agent_harness import snapshot as s
from agent_harness.benchmarks import phase1 as m1
from agent_harness.benchmarks.fixtures import fixtures, roundtrip
from agent_harness.inside import mount_issues


class Sources(unittest.TestCase):
    def setUp(self):
        t = TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        s.init(self.root)
        self.tree = {"lib/a.py": [False, "π\r\nline"], "b": [True, "other"]}
        s.materialize(self.root, self.tree)
        self.rev = s.commit(self.root)

    def snap(self):
        return s.snapshot(self.root, self.rev, {"lib/a.py"})

    def test_explicit_inputs(self):
        self.assertEqual(self.snap(), {"lib/a.py": self.tree["lib/a.py"]})

    def test_dirty_same_size(self):
        (self.root / "b").write_text("otHer")
        with self.assertRaises(ValueError):
            self.snap()

    def test_untracked(self):
        (self.root / "extra").touch()
        with self.assertRaisesRegex(ValueError, "extra"):
            self.snap()

    def test_deleted(self):
        (self.root / "b").unlink()
        with self.assertRaises(ValueError):
            self.snap()

    def test_index(self):
        (self.root / "b").write_text("staged")
        s.git(self.root, "add", "b")
        (self.root / "b").write_text("other")
        with self.assertRaisesRegex(ValueError, "staged"):
            self.snap()

    def test_source_link(self):
        (self.root / "link").symlink_to("b")
        self.rev = s.commit(self.root)
        with self.assertRaises(ValueError):
            self.snap()

    def test_source_submodule(self):
        s.git(self.root, "update-index", "--add", "--cacheinfo", f"160000,{self.rev},nested")
        s.git(
            self.root, "-c", "user.name=Fixture", "-c", "user.email=a@b", "commit", "-qm", "gitlink"
        )
        self.rev = s.git(self.root, "rev-parse", "HEAD").decode().strip()
        with self.assertRaisesRegex(ValueError, "submodules"):
            self.snap()

    def test_no_link_fifo_or_hardlink(self):
        dest = self.root / "extra"
        for kind in ("link", "fifo", "hard"):
            if kind == "link":
                dest.symlink_to("b")
            elif kind == "fifo":
                os.mkfifo(dest)
            else:
                os.link(self.root / "b", dest)
            with self.assertRaises(ValueError):
                s.read_tree(self.root, set(self.tree) | {"extra"})
            dest.unlink()

    def test_path(self):
        for part in (
            "../x",
            "/etc/passwd",
            ".git/HEAD",
            ".ssh/id",
            "a/../b",
            "a/b.log",
            "a//b",
            ".env",
            "dir/k.pem",
            "build/x",
            ".agent_notes.md",
            ".gitattributes",
            "x\ny",
        ):
            with self.subTest(part=part), self.assertRaises(ValueError):
                s.path_ok(part)

    def test_conflicts(self):
        with self.assertRaises(ValueError):
            s.export({}, {"foo": [False, ""], "foo/bar": [False, "a"]}, {"foo", "foo/bar"})

    def test_bad_contents(self):
        for text in (
            "a\0b",
            "x" * (s.MAX_BYTES + 1),
            "version https://git-lfs.github.com/spec/v1\n",
        ):
            with self.assertRaises(ValueError):
                s.export({}, {"a": [False, text]}, {"a"})

    def test_destinations(self):
        with self.assertRaises(ValueError):
            s.export(self.tree, {"extra": [False, "x"]}, set(self.tree))

    def test_roundtrip(self):
        self.assertTrue(roundtrip(self.root)["source_unchanged"])

    def test_noop_and_crlf(self):
        self.assertEqual(s.export(self.tree, self.tree, self.tree), b"")
        self.assertIn(b"No newline", s.export(self.tree, {}, self.tree))

    def test_smoke(self):
        results = fixtures(self.root)
        for key in ("P1", "R1"):
            self.assertNotEqual(results[key]["broken"]["code"], 0)
            self.assertEqual(results[key]["fixed"]["code"], 0)


class Boundary(unittest.TestCase):
    def test_controls(self):
        self.assertEqual(len(m1.controls()), 15)

    def test_timeout(self):
        r = sb.bounded(["/usr/bin/sleep", "4"], {}, 0.1)
        self.assertTrue(r["timeout"])
        self.assertLess(r["seconds"], 2)

    def test_cap(self):
        r = sb.bounded(
            [
                sys.executable,
                "-I",
                "-c",
                "import sys;sys.stdout.buffer.write(sys.stdin.buffer.read());print('done',file=sys.stderr)",
            ],
            {},
            5,
            1234,
            b"x" * 1000000,
        )
        self.assertEqual(r["omitted"], 1000005 - 1234)
        self.assertEqual(len(r["stdout"]) + len(r["stderr"]), 1234)

    def test_flags(self):
        flags = sb.flags("name", "a" * 64, 90)
        for x in (
            "--network=none",
            "--read-only",
            "--cap-drop=all",
            "--pull=never",
            "--user=10001:10001",
        ):
            self.assertIn(x, flags)
        with self.assertRaises(ValueError):
            sb.flags("name", "latest", 90)

    def test_podman_tmpfs_options(self):
        for memory in (128, 1024):
            args = sb.flags("name", "a" * 64, 90, memory)
            mounts = [a.removeprefix("--tmpfs=") for a in args if a.startswith("--tmpfs=")]
            self.assertEqual(len(mounts), 2)
            expected = {"/work": ("size=64m", "exec"), "/tmp": ("size=128m", "noexec")}
            for mount in mounts:
                path, options = mount.split(":", 1)
                size, execution = expected.pop(path)
                self.assertCountEqual(
                    options.split(","), ["rw", "nosuid", "nodev", "mode=1777", size, execution]
                )
            self.assertFalse(expected)

    def test_explicit_empty_subscription_file(self):
        with TemporaryDirectory() as tmp:
            runner = sb.Runner(Path(tmp))
            with patch.object(sb, "bounded") as invoke:
                runner.pod("run", "image")
                argv = invoke.call_args.args[0]
                self.assertEqual(argv[:2], ["/usr/bin/podman", "--default-mounts-file"])
                self.assertEqual(argv[3:], ["run", "image"])
                self.assertFalse(
                    [
                        s
                        for s in Path(argv[2]).read_text().splitlines()
                        if s.strip() and not s.startswith("#")
                    ]
                )
            self.assertIn("--passwd=false", sb.flags("name", "a" * 64, 90))

    def test_mount_diagnostics(self):
        rows = [
            f"1 2 0:3 /private-source {p} rw - tmpfs tmpfs rw".split()
            for p in ("/work", "/tmp", "/dev/shm", "/run/.containerenv", "/sys/fs/cgroup")
        ]
        self.assertEqual(mount_issues(rows, False, []), [])
        rows.append("1 2 0:3 /private-source /unexpected ro - ext4 /private rw".split())
        self.assertEqual(
            mount_issues(rows, True, ["/dev/nvidia0"]),
            [
                {"unexpected_mount": "/unexpected", "filesystem": "ext4"},
                {"forbidden_path": "/run/secrets"},
                {"forbidden_device": "/dev/nvidia0"},
            ],
        )

    def test_rejected_mount_stops_before_seed(self):
        with TemporaryDirectory() as tmp:
            runner = sb.Runner(Path(tmp))
            runner.image = "a" * 64
            issues = [{"forbidden_path": "/run/secrets"}]
            checks = dict.fromkeys(sb.REQUIRED, True)
            checks.update(mounts=False, mount_issues=issues)
            reply = dict(code=0, timeout=False, omitted=0, stdout=json.dumps(checks))
            with (
                patch.object(runner, "pod", return_value=reply) as pod,
                patch.object(runner, "remove", return_value=0) as rm,
            ):
                with self.assertRaisesRegex(RuntimeError, "/run/secrets"):
                    runner.run({}, set(), ["/usr/bin/true"])
                self.assertEqual(runner.metrics[-1]["mount_issues"], issues)
                self.assertEqual(pod.call_count, 2)
                rm.assert_called_once()

    def test_no_seed_on_missing_control(self):
        with TemporaryDirectory() as temp:
            r = sb.Runner(Path(temp))
            r.image = "a" * 64

            def bad(*args, **kw):
                return dict(timeout=False, code=0, omitted=0, stdout='{"mount_issues":[]}')

            with (
                patch.object(r, "pod", side_effect=bad) as pod,
                patch.object(r, "remove", return_value=0) as rm,
            ):
                with self.assertRaises(RuntimeError):
                    r.run({}, set(), ["/usr/bin/true"])
                self.assertEqual(pod.call_count, 2)
                rm.assert_called_once()

    def test_refuse_unknown_cleanup(self):
        with TemporaryDirectory() as temp:
            r = sb.Runner(Path(temp))
            with self.assertRaises(RuntimeError):
                r.remove("someone-else")

    def test_helper(self):
        with TemporaryDirectory() as t:
            cmd = [sys.executable, "-I", "-B", str(Path("agent_harness/inside.py").resolve())]
            tree = {"src/a": [True, "π\r\n"]}
            subprocess.run(cmd + ["seed"], cwd=t, input=json.dumps(tree).encode(), check=True)
            self.assertEqual(
                json.loads(subprocess.check_output(cmd + ["collect"], cwd=t, input=b'["src/a"]')),
                tree,
            )

    def test_stress_source(self):
        compile(m1.STRESS, "stress", "exec")
        compile(m1.MEMORY_TEST, "memory", "exec")
