import io
import json
import subprocess
import tarfile
import time
import unittest
from contextlib import chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from agent_harness import agent, driver, image, interventions, output, runtime, snapshot, tools
from agent_harness.benchmarks import benchmark_image
from agent_harness.benchmarks.phase2 import choice
from agent_harness.benchmarks.pins import PIN


class Portable(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.model = self.root / "test.gguf"
        self.model.touch()
        self.routes = self.root / "custom-driver"
        self.runner = Mock(state=self.root)
        self.runner.prepare.return_value = "image"
        # A matching marker lets the synthetic runner skip tar inspection.
        stub = self.root / "phase2.tar"
        stub.write_bytes(b"updated toolchain")
        runtime.store(
            stub.with_suffix(".helpers.json"),
            dict(archive_sha256=runtime.digest(stub), helpers=runtime.helper_digests()),
        )
        self.args = SimpleNamespace(
            repo=self.root / "target", routes=self.routes, gpus="3", pins=None
        )

    def script(self, code):
        self.routes.write_text("#!/usr/bin/python3 -I\nimport time, sys, json, os\n" + code)
        self.routes.chmod(0o700)

    def test_in_memory_edits(self):
        from test_phase2 import FixtureRunner

        runner = FixtureRunner()
        session = tools.Session(
            runner,
            {"a": [True, "aab"], "ro": [False, "r"]},
            {"a", "b", "ro", "a/x"},
            editable={"a", "b", "a/x"},
            sandbox_file_ops=False,
        )

        def dispatch(tool, **args):
            return json.loads(session.dispatch(choice(len(session.seen), tool, **args)))

        for old, error in [("a", "ambiguous_match"), ("z", "no_match")]:
            self.assertEqual(dispatch("edit_file", path="a", old=old, new="c")["error_code"], error)
        for path, error in [
            ("ro", "protected_path"),
            ("a", "already_exists"),
            ("x", "denied"),
            ("a/x", "invalid_tree"),
        ]:
            self.assertEqual(dispatch("write_file", path=path, content="c")["error_code"], error)
        self.assertTrue(dispatch("edit_file", path="a", old="b", new="c")["workspace_changed"])
        self.assertTrue(dispatch("write_file", path="b", content="new")["workspace_changed"])
        self.assertEqual(session.tree["a"], [True, "aac"])
        self.assertEqual(session.tree["b"], [False, "new"])
        session.deadline = 0
        self.assertEqual(
            dispatch("edit_file", path="a", old="c", new="d")["error_code"], "budget_exhausted"
        )
        self.assertEqual(runner.starts, 0)
        session.deadline = None
        dispatch("bash", command="true")
        self.assertEqual(runner.starts, 1)

    def test_production_edit_policy(self):
        self.assertFalse(runtime.production_options(self.args)["sandbox_file_ops"])
        self.args.sandbox_file_ops = True
        self.assertTrue(runtime.production_options(self.args)["sandbox_file_ops"])
        self.args.sandbox_file_ops = False
        self.args.pins = self.root / "pins.json"
        self.args.pins.write_text('{"build":"example"}')
        self.assertTrue(runtime.production_options(self.args)["sandbox_file_ops"])

    def test_model_cache(self):
        cache = self.root / "model_hashes.json"
        cache.write_text("{")

        def lookup():
            return runtime.cached_model_digest(
                self.root, self.model, runtime.file_identity(self.model), force_hash=False
            )

        with patch.object(runtime, "digest", wraps=runtime.digest) as hashed:
            self.assertEqual(lookup(), lookup())
            hashed.assert_called_once_with(self.model)
            self.assertEqual(cache.stat().st_mode & 0o777, 0o600)
            self.model.write_bytes(b"updated")
            lookup()
            self.assertEqual(hashed.call_count, 2)
            with patch.object(
                runtime, "file_identity", side_effect=[runtime.file_identity(self.model), []]
            ):
                with self.assertRaisesRegex(RuntimeError, "model changed"):
                    lookup()
            for i in reversed(range(33)):
                self.model = self.root / str(i)
                self.model.touch()
                lookup()
            entries = json.loads(cache.read_text())
            self.assertEqual(len(entries), 32)
            self.assertNotIn(str(self.root / "32"), entries)

    def test_model_cache_bypass(self):
        self.routes.touch()
        (self.root / "routes").touch()
        options = runtime.production_options(self.args)
        with chdir(self.root), patch.object(runtime, "digest", wraps=runtime.digest) as hashed:
            profile = runtime.preflight(self.runner, self.model, production=options)
            options["pins"] = {"model_sha256": profile["model_sha256"]}
            runtime.preflight(self.runner, self.model, production=options)
            with self.assertRaisesRegex(RuntimeError, "rootfs_sha256"):
                runtime.preflight(self.runner, self.model)
            self.assertEqual(hashed.call_args_list.count(call(self.model)), 3)

    def test_production(self):
        self.script("""
for line in sys.stdin:
    assert os.environ["CUDA_VISIBLE_DEVICES"]=="3"
    if json.loads(line)["op"]=="props":
        print(json.dumps(dict(total_slots=1,default_generation_settings=dict(n_ctx=32768),
              chat_template="local",model_path=sys.argv[2],build_info="new")),flush=True)
    else:
        print('{"input_tokens":500}',flush=True)
""")
        original = runtime.source_hash()
        with chdir(self.root), patch.object(runtime, "gpu_memory", side_effect=AssertionError):
            options = runtime.production_options(self.args)
            profile = runtime.preflight(self.runner, self.model, production=options)
            self.assertEqual(original, profile["source_revision"])
            self.assertNotIn("--tensor-split", profile["flags"])
            with runtime.fresh_model(
                self.root, "single", self.model, time.monotonic() + 5, profile
            ):
                self.assertEqual(profile["empty_tokens"], 500)
                self.assertEqual(profile["build"], "new")
            options["pins"] = {"build": "old"}
            with self.assertRaisesRegex(RuntimeError, "pin mismatch: build"):
                with runtime.fresh_model(
                    self.root, "bad", self.model, time.monotonic() + 5, profile
                ):
                    self.fail()
            options["pins"] = {"rootfs_sha256": "0" * 64}
            with self.assertRaisesRegex(RuntimeError, "rootfs_sha256"):
                runtime.preflight(self.runner, self.model, production=options)
            self.runner.prepare.assert_called_once()
            self.routes.rename(self.root / "routes")
            with self.assertRaisesRegex(RuntimeError, "rootfs_sha256"):
                runtime.preflight(self.runner, self.model)

    def test_multi_and_pins(self):
        self.args.gpus = "0,2,3"
        opts = runtime.production_options(self.args)
        self.assertIn("1,1,1", driver.flags_for(self.model, 32768, True, split=opts["split"]))
        self.args.gpus = "1,1"
        with self.assertRaises(RuntimeError):
            runtime.production_options(self.args)
        p = self.root / "pins.json"
        for invalid in ({}, {"unknown": 12}, {"empty_tokens": True}, {"model_sha256": "bad"}):
            p.write_text(json.dumps(invalid))
            with self.assertRaises(RuntimeError):
                runtime.load_pins(p)
        p.write_text(json.dumps(PIN))
        self.assertEqual(runtime.load_pins(p), PIN)

    def test_partial_line_and_backpressure(self):
        for size in (1, 1000000):
            self.script('os.write(1,b"{")\ntime.sleep(4)')
            start = time.monotonic()
            with self.assertRaises(TimeoutError):
                with driver.launch(
                    self.root, "partial", self.model, 1, False, routes=self.routes
                ) as d:
                    d.timeout = 0.15
                    d("props", "x" * size)
            self.assertLess(time.monotonic() - start, 2)
            self.assertIsNotNone(d.proc.poll())

    def test_absolute_deadline(self):
        self.script('os.write(1,b"{")\ntime.sleep(4)')
        start = time.monotonic()
        with self.assertRaises(agent.Deadline):
            with driver.launch(
                self.root, "wall", self.model, 1, False, routes=self.routes, deadline=start + 0.2
            ) as d:
                d("props", {})
        self.assertLess(time.monotonic() - start, 2)
        self.assertIsNotNone(d.proc.poll())

    def test_buffered_lines(self):
        self.script('sys.stdin.readline()\nos.write(1,b\'{"a":1}\\n{"a":2}\\n\')\nsys.stdin.read()')
        with driver.launch(self.root, "lines", self.model, 1, False, routes=self.routes) as d:
            d.timeout = 1
            self.assertEqual([d("count", {})["a"] for _ in range(2)], [1, 2])

    def test_cancel(self):
        self.script("time.sleep(4)")
        for exc in (agent.Deadline, KeyboardInterrupt):
            start = time.monotonic()
            with self.assertRaises(exc):
                with driver.launch(
                    self.root, "cancel", self.model, 1, False, routes=self.routes
                ) as d:
                    raise exc()
            self.assertLess(time.monotonic() - start, 2)
            self.assertIsNotNone(d.proc.poll())

    def test_snapshot_fanout(self):
        repo = self.root / "repo"
        repo.mkdir()
        snapshot.init(repo)
        tree = {"src/" + str(i): [bool(i % 2), "π\r\n" + str(i)] for i in range(40)}
        snapshot.materialize(repo, tree)
        rev = snapshot.commit(repo)
        with patch.object(snapshot, "git", wraps=snapshot.git) as git:
            self.assertEqual(snapshot.snapshot(repo, rev, set(tree)), tree)
            self.assertLessEqual(git.call_count, 6)
        (repo / "src/2").write_text("π\r\n3")
        with self.assertRaisesRegex(ValueError, "dirty checkout"):
            snapshot.snapshot(repo, rev, {"src/1"})
        (repo / "src").rename(self.root / "outside")
        (repo / "src").symlink_to(self.root / "outside")
        with self.assertRaises(ValueError):
            snapshot.snapshot(repo, rev, {"src/1"})

    def test_hints_and_read(self):
        s = tools.Session(None, {"a": [False, "first\nsecond\naaaa"]}, {"a"})
        row = json.loads(s.dispatch(choice(1, "read_file", path="a", start=2, end=2)))
        self.assertEqual(row["content"], "2 | second\n")

        def hint(i, old):
            return json.loads(s.dispatch(choice(i, "edit_file", path="a", old=old, new="new")))[
                "content"
            ]

        self.assertIn("2 | second", hint(2, "\nsecond\nother"))
        self.assertNotIn("1 |", hint(3, "absent"))
        self.assertIn("3 matches", hint(4, "aa"))

    def test_budget_search(self):
        for n in (0, 1, 1111, 3900):
            build = Mock(side_effect=lambda k: {"content": "x" * k})
            row = output.shrink(
                build, 5000, lambda t: 1 if len(json.loads(t)["content"]) <= n else 1201
            )
            self.assertEqual(len(row["content"]), n)
            self.assertLessEqual(build.call_count, 13)
        history = []
        for i in range(30):
            history.extend(
                [
                    dict(role="assistant", tool_calls=[dict(id=i)]),
                    dict(role="tool", tool_call_id=i, content="x" * 500),
                ]
            )
        count = Mock(side_effect=lambda h: len(json.dumps(h)))
        reduced = interventions.rebuild(history, count, 5000)
        self.assertLessEqual(count.call_count, 6)
        self.assertLessEqual(len(json.dumps(reduced)), 5000)
        self.assertEqual(reduced[-12:], history[-12:])

    def test_archive_helper_staleness_and_atomic_build(self):
        archive = self.root / "stale.tar"
        with tarfile.open(archive, "w") as tar:
            for name, body in (("opt/inside.py", b"old"), ("opt/tool_helper.py", b"old")):
                info = tarfile.TarInfo(name)
                info.size = len(body)
                tar.addfile(info, io.BytesIO(body))

        def fake_build(target):
            with tarfile.open(target, "w") as tar:
                for name in ("inside.py", "tool_helper.py"):
                    data = (Path(runtime.__file__).with_name(name)).read_bytes()
                    info = tarfile.TarInfo("opt/" + name)
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
            return runtime.digest(Path(target))

        with patch.object(runtime, "build", side_effect=fake_build) as builder:
            runtime.ensure_archive(archive, allow_rebuild=False)
            builder.assert_not_called()
            runtime.ensure_archive(archive, allow_rebuild=True)
            self.assertEqual(builder.call_count, 1)
            runtime.ensure_archive(archive, allow_rebuild=True)
            self.assertEqual(builder.call_count, 1)

            marker = archive.with_suffix(".helpers.json")
            self.assertEqual(json.loads(marker.read_text())["helpers"], runtime.helper_digests())
            with patch.object(tarfile, "open", side_effect=AssertionError):
                runtime.ensure_archive(archive, allow_rebuild=True)
            for damaged in (None, b"{", b"{}", b'{"archive_sha256":"wrong"}'):
                if damaged is None:
                    marker.unlink()
                else:
                    marker.write_bytes(damaged)
                result = runtime.ensure_archive(archive, allow_rebuild=True)
                self.assertEqual(json.loads(marker.read_text())["archive_sha256"], result)
            self.assertEqual(builder.call_count, 1)

            # Truncate immediately after both complete helpers, before tar end blocks.
            with tarfile.open(archive) as tar:
                tar.getmembers()
                end = tar.offset
            archive.write_bytes(archive.read_bytes()[:end])
            runtime.ensure_archive(archive, allow_rebuild=True)
            self.assertEqual(builder.call_count, 2)
            archive.write_bytes(b"damaged cache")
            with patch.object(runtime, "helper_digests", side_effect=AssertionError):
                pinned = runtime.ensure_archive(archive, allow_rebuild=False)
                self.assertEqual(pinned, runtime.digest(archive))
            self.assertEqual(builder.call_count, 2)
            runtime.ensure_archive(archive, allow_rebuild=True)
            self.assertEqual(builder.call_count, 3)
            marker.unlink()
            archive.write_bytes(b"broken without marker")
            runtime.ensure_archive(archive, allow_rebuild=True)
            self.assertEqual(builder.call_count, 4)

    def test_archive_publish_failure_keeps_previous_image(self):
        target = self.root / "image.tar"
        target.write_bytes(b"previous")
        for operation in ("fsync", "replace"):
            with (
                self.subTest(operation=operation),
                patch.object(image.os, operation, side_effect=OSError("write failure")),
            ):
                with self.assertRaisesRegex(OSError, "write failure"):
                    with image.atomic_archive(target) as tmp:
                        self.assertEqual(tmp.parent, target.parent)
                        tmp.write_bytes(b"new")
                self.assertFalse(tmp.exists())
                self.assertEqual(target.read_bytes(), b"previous")
        with patch.object(image, "sync_dir") as sync:
            with image.atomic_archive(target) as tmp:
                tmp.write_bytes(b"complete")
            sync.assert_called_once_with(target.parent)
        self.assertEqual(target.read_bytes(), b"complete")

    def test_benchmark_extension_failure_cleans_up(self):
        target = self.root / "phase4.tar"
        target.write_bytes(b"previous")
        with (
            patch.object(benchmark_image, "ROOT", self.root),
            patch.object(benchmark_image, "IMAGE", target),
            patch.dict(PIN, rootfs_sha256=runtime.digest(self.root / "phase2.tar")),
            patch.object(benchmark_image, "extend", side_effect=RuntimeError("bad wheel")),
            self.assertRaisesRegex(RuntimeError, "bad wheel"),
        ):
            benchmark_image.build()
        self.assertEqual(target.read_bytes(), b"previous")
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_system_library_paths(self):
        for prefix in ("lib", "lib64", "lib/x86_64-linux-gnu"):
            self.assertEqual(image.archive_path("/" + prefix + "/a.so"), "usr/" + prefix + "/a.so")
            self.assertEqual(
                image.archive_path("/usr/" + prefix + "/a.so"), "usr/" + prefix + "/a.so"
            )
        with patch.object(benchmark_image.subprocess, "check_output", return_value="\n"):
            with self.assertRaisesRegex(RuntimeError, "purelib"):
                benchmark_image.purelib()

    def test_driver_broken_pipe(self):
        self.script("sys.exit(0)")
        with driver.launch(self.root, "broken", self.model, 1, False, routes=self.routes) as d:
            self.assertEqual(d.proc.wait(timeout=5), 0)
            with self.assertRaisesRegex(RuntimeError, r"^driver stopped, see broken\.log$"):
                d("props", {})

    def test_launch_preserves_exception_after_kill_timeout(self):
        for failure in (agent.Deadline(), KeyboardInterrupt()):
            proc = Mock()
            proc.wait.side_effect = subprocess.TimeoutExpired(["routes"], 1)
            with (
                patch.object(driver.subprocess, "Popen", return_value=proc),
                patch.object(driver, "Driver"),
                self.assertRaises(type(failure)) as caught,
            ):
                with driver.launch(self.root, "slow", self.model, 1, False, routes=self.routes):
                    raise failure
            self.assertIs(caught.exception, failure)
            proc.terminate.assert_called_once()
            proc.kill.assert_called_once()
            self.assertEqual(proc.wait.call_args_list, [call(timeout=0.2), call(timeout=5)])
            proc.stdin.close.assert_called_once()
            proc.stdout.close.assert_called_once()
