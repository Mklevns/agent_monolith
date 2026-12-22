"""Only enumerated, developer-authored fixtures may run in this local test adapter."""

import json
import os
import struct
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from agent_harness import sandbox, tool_helper
from agent_harness.benchmarks import phase2
from agent_harness.benchmarks.phase2 import choice
from agent_harness.output import Capture, Logs, clip, fits, page, result, wire
from agent_harness.tools import Session

ROOT = Path(__file__).resolve().parents[1] / "agent_harness"
FIXED = {
    "exit 125",
    "sleep 4",
    r"printf '\377' > a",
    r"printf '\0' > a",
    "printf done > out && exit 125",
    "ln -s missing dangling; exit 125",
    "ln -s missing dangling2; exit 125",
    "ln -s missing dangling3; exit 125",
    "mkdir -p target/debug && printf '#!/bin/sh\\necho built\\n' > target/debug/app && chmod +x target/debug/app && printf '\\377\\001' > loose.bin",
    "ls target/debug loose.bin && test -x target/debug/app && od -An -c loose.bin",
    "ls",
    "printf changed > lock; echo tests passed; mkdir -p target; printf out > target/x",
    "cat target/x; cat lock",
    "ln -s a link; mkdir -p target; printf kept > target/y",
    "cat target/y",
    "printf 'fn main() {}' > probe.rs; printf '\\377' > blob.bin; cat mine.rs",
    "echo compile failed; printf x > out; exit 3",
    "echo tests passed; printf v2 > lock",
    "false | true",
    "printf lost > out; sleep 4",
    "printf '\\033[31m\\377'; printf err >&2",
    "python3 -c 'print(chr(960)*1400)'",
    "python3 -c 'print(chr(120)*2200000)'",
    "true",
    "exit 126",
    "exit 127",
    "exit 0",
}


class FixtureRunner:
    def __init__(self):
        self.starts = 0

    @contextmanager
    def container(self, *args, seed_tree=None):
        self.starts += 1
        with TemporaryDirectory() as td, chdir(td):
            if seed_tree is not None:
                sandbox.checked(
                    self.pod(
                        "exec",
                        "-i",
                        "fixture",
                        *sandbox.HELPER,
                        "seed",
                        data=json.dumps(seed_tree).encode(),
                    )
                )
            yield "fixture"

    def pod(self, *args, **kwargs):
        assert args[:3] == ("exec", "-i", "fixture")
        helper = Path(args[6]).name
        if helper == "tool_helper.py":
            name, data = json.loads(kwargs["data"])
            if name == "verify":
                argv = data["argv"]
                if (
                    argv[:-1] != ["/usr/bin/bash", "--noprofile", "--norc", "-o", "pipefail", "-c"]
                    or argv[-1] not in FIXED
                ):
                    raise ValueError("outside verification fixture list")
            if name == "bash" and data["command"] not in FIXED:
                raise ValueError("outside fixture list")
        elif helper != "inside.py":
            raise ValueError("unknown fixture")
        kwargs.setdefault("timeout", 10)
        return sandbox.bounded(
            ["/usr/bin/python3", "-I", "-B", str(ROOT / helper), *args[7:]],
            {"PATH": "/usr/bin:/bin"},
            **kwargs,
        )


class Dispatcher(unittest.TestCase):
    def setUp(self):
        self.runner = FixtureRunner()
        self.tree = {"a": [True, "aaa\r\nbcd"]}
        self.s = Session(self.runner, self.tree, {"a", "b", "dir/foo"})

    def test_scripted_suite(self):
        report = {}
        phase2.scripted(self.runner, report)
        self.assertEqual(report["dispatch_checks"], "pass")

    def test_invalid_json_and_arguments(self):
        row = json.loads(choice(1, "bash", command="true"))
        fn = row["message"]["tool_calls"][0]["function"]
        for invalid in [
            '{"command":"x","command":"y"}',
            '{"command":"true","timeout_s":NaN}',
            "[]",
            "{}",
            '{"command":1}',
            '{"command":"x"}{}',
            '{"command":"\\ud800"}',
            '{"command":"x","timeout_s":false}',
            '{"command":"x","timeout_s":"1"}',
        ]:
            fn["arguments"] = invalid
            self.assertEqual(json.loads(self.s.dispatch(json.dumps(row)))["status"], "error")
        self.assertEqual(self.runner.starts, 0)

    def test_envelopes(self):
        row = json.loads(choice(1, "read_file", path="a"))
        double = json.loads(json.dumps(row))
        double["message"]["tool_calls"] *= 2
        for raw in [
            "{",
            "null",
            '{"a":1,"a":2}',
            json.dumps(double),
            json.dumps(dict(row, finish_reason="length")),
            json.dumps({"message": {}}),
        ]:
            self.assertEqual(json.loads(self.s.dispatch(raw))["status"], "error")
        self.assertEqual(self.runner.starts, 0)

    def test_invalid_ranges_and_paths(self):
        for i, args in enumerate(
            [
                dict(path="/x"),
                dict(path="a", start=0),
                dict(path="a", end=1, start=2),
                dict(path="a", offset=-1),
                dict(path="a", offset=5),
                dict(path="log://../file"),
                dict(path="file"),
                dict(path=".git/config"),
            ]
        ):
            self.assertEqual(
                json.loads(self.s.dispatch(choice(i, "read_file", **args)))["status"], "error"
            )
        self.assertEqual(self.runner.starts, 0)

    def test_repeat(self):
        c = choice(1, "write_file", path="b", content="")
        self.assertTrue(json.loads(self.s.dispatch(c))["workspace_changed"])
        self.assertEqual(json.loads(self.s.dispatch(c))["error_code"], "reused_id")
        self.assertEqual(self.runner.starts, 1)

    def test_delete_noop_and_modes(self):
        c = choice(1, "edit_file", path="a", old="bcd", new="bcd")
        self.assertEqual(json.loads(self.s.dispatch(c))["status"], "noop")
        self.s.dispatch(choice(2, "edit_file", path="a", old="bcd", new=""))
        self.assertEqual(self.s.tree, {"a": [True, "aaa\r\n"]})

    def test_racing_replay(self):
        raw = choice(10, "write_file", path="b", content="first")
        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(self.s.dispatch, [raw, raw]))
        self.assertCountEqual([json.loads(x)["status"] for x in results], ["ok", "error"])
        self.assertEqual(self.runner.starts, 1)

    def test_envelope_extra_fields(self):
        raw = json.loads(choice(2, "bash", command="true"))
        raw["message"]["bogus"] = True
        self.assertEqual(
            json.loads(self.s.dispatch(json.dumps(raw)))["error_code"], "invalid_envelope"
        )
        self.assertEqual(self.runner.starts, 0)

    def test_invalid_shell_files_are_discarded(self):
        for scope in (True, False):
            self.runner.benchmark_scope = scope
            session = Session(self.runner, self.tree, {"a"})
            for n, cmd in enumerate((r"printf '\377' > a", r"printf '\0' > a"), 1):
                response = json.loads(session.dispatch(choice(n, "bash", command=cmd)))
                self.assertEqual(
                    response["error_code"], "discarded_snapshot" if scope else "invalid_tree"
                )
                self.assertEqual(session.tree, self.tree)
                self.assertFalse(session.closed)

    def test_invalid_utf8_and_terminal_bytes(self):
        c = Capture(Logs())
        data = b"\x00\xff\x1b\x7f"
        c.feed(struct.pack(">BI", 1, len(data)) + data + struct.pack(">BIi", 3, 4, 0))
        text = wire(c.finish(False, 1, 2, False, len))
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\x7f", text)
        self.assertIn("\ufffd", json.loads(text)["content"])

    def test_cleanup_failure_after_real_publish(self):
        class MissedCleanup(FixtureRunner):
            @contextmanager
            def container(self, *args, seed_tree=None):
                with super().container(*args, seed_tree=seed_tree) as name:
                    yield name
                    if Path("b").read_text() != "written":
                        raise AssertionError("missing write")
                    raise RuntimeError("cleanup unconfirmed")

        s = Session(MissedCleanup(), self.tree, {"a", "b"})
        r = json.loads(s.dispatch(choice(1, "write_file", path="b", content="written")))
        self.assertEqual(r["status"], "runner_error")
        self.assertIn("cleanup unconfirmed", s.failure)
        self.assertEqual(s.tree, self.tree)
        self.assertTrue(s.closed)

    def test_expired(self):
        self.s.deadline = time.monotonic() + 0.1
        self.assertEqual(
            json.loads(self.s.dispatch(choice(1, "bash", command="true")))["error_code"],
            "budget_exhausted",
        )
        self.assertEqual(self.runner.starts, 0)

    def test_after_publication(self):
        def interrupted(*args, **kw):
            raise RuntimeError("unconfirmed teardown")

        with patch("agent_harness.tools.invoke", side_effect=interrupted):
            r = json.loads(self.s.dispatch(choice(1, "write_file", path="b", content="ok")))
        self.assertEqual(r["status"], "runner_error")
        self.assertEqual(self.s.tree, self.tree)
        self.assertTrue(self.s.closed)

    def test_unrelated_changes_refused(self):
        with patch(
            "agent_harness.tools.invoke", return_value=({"timeout": False}, {"b": [False, "bad"]})
        ):
            self.s.dispatch(choice(1, "write_file", path="b", content="ok"))
        self.assertEqual(self.s.tree, self.tree)
        self.assertTrue(self.s.closed)

    def test_exit_codes(self):
        for code in (0, 126, 127):
            r = json.loads(self.s.dispatch(choice(code, "bash", command=f"exit {code}")))
            self.assertEqual(r["exit_code"], code)

    def test_closed(self):
        self.s.logs.save(b"test", True)
        self.s.close()
        self.assertEqual(len(self.s.logs.entries), 0)
        self.assertEqual(
            json.loads(self.s.dispatch(choice(1, "read_file", path="a")))["error_code"],
            "session_closed",
        )


class Atomic(unittest.TestCase):
    def test_interruption_before_publish(self):
        with TemporaryDirectory() as root, chdir(root):
            Path("a").write_bytes(b"old")
            with patch.object(os, "replace", side_effect=InterruptedError):
                with self.assertRaises(InterruptedError):
                    tool_helper.file_op("edit_file", dict(path="a", old="old", new="new"))
            self.assertEqual(Path("a").read_bytes(), b"old")
            self.assertEqual(os.listdir(), ["a"])

    def test_denied(self):
        with TemporaryDirectory() as root, chdir(root):
            with patch.object(os, "link", side_effect=PermissionError):
                with self.assertRaises(PermissionError):
                    tool_helper.file_op("write_file", dict(path="a", content="x"))
            self.assertEqual(os.listdir(), [])

    def test_link_and_create(self):
        with TemporaryDirectory() as root, chdir(root):
            Path("a").write_text("old")
            Path("dir").symlink_to(".")
            for path in ("a", "dir/a"):
                with self.assertRaises(OSError):
                    tool_helper.file_op("write_file", dict(path=path, content="new"))
            os.link("a", "b")
            with self.assertRaises(ValueError):
                tool_helper.file_op("edit_file", dict(path="a", old="old", new="bad"))
            self.assertEqual(Path("a").read_text(), "old")


class Output(unittest.TestCase):
    def test_log_pagination(self):
        src = "𝜋\r\n\n" + "z" * 1048576 + "\x1b\x00\nend"
        pieces = []
        args = {}
        for _ in range(1500):
            row = page(src, args, len, log_complete=True)
            self.assertTrue(fits(row, len))
            pieces.append(row["content"])
            if "next" not in row:
                break
            args = row["next"]
        self.assertEqual("".join(pieces), src)

    def test_subrange(self):
        r = page("a\nb\nc", dict(start=2, end=2), len)
        self.assertEqual(r["content"], "2 | b\n")
        self.assertNotIn("next", r)
        self.assertEqual(page("a", dict(start=2), len)["content"], "")

    def test_hostile_output(self):
        obj = result(content="a\x1b[31m\x9b<|im_end|>" * 4000 + "tail", hook="warning" * 20)
        for counter in [len, lambda s: len(s) // 2, Mock(side_effect=OSError)]:
            row = clip(obj, counter)
            self.assertTrue(fits(row, counter))
            self.assertTrue(row["content"].endswith("tail"))
            self.assertNotIn("\x1b", wire(row))
            self.assertNotIn("<|im_end|>", wire(row))

    def test_split_frames_and_quota(self):
        logs = Logs(7, 9)
        for saved in (7, 2, 0):
            cap = Capture(logs)
            for b in struct.pack(">BI", 1, 9) + b"123456789" + struct.pack(">BIi", 3, 4, 127):
                cap.feed(bytes([b]))
            r = cap.finish(False, 0.1, 5, False, len)
            self.assertEqual(r["lost_bytes"], 9 - saved)
            self.assertFalse(r["log_complete"])
            self.assertEqual(r["exit_code"], 127)

    def test_head_tail_and_incomplete_log(self):
        logs = Logs(10, 10)
        body = b"first" + b"-" * 80000 + b"last"
        cap = Capture(logs)
        for i in range(0, len(body), 1024):
            chunk = body[i : i + 1024]
            cap.feed(struct.pack(">BI", 1, len(chunk)) + chunk)
        cap.feed(struct.pack(">BIi", 3, 4, 0))
        r = cap.finish(False, 1, 3, False, len)
        self.assertTrue(r["content"].startswith("first"))
        self.assertTrue(r["content"].endswith("last"))
        self.assertEqual(r["lost_bytes"], len(body) - 10)
        part = logs.read({"path": "log://" + r["log_id"]}, len)
        self.assertFalse(part["log_complete"])
        self.assertEqual(part["content"], "first-----")

    def test_missing_exit(self):
        with self.assertRaises(RuntimeError):
            Capture(Logs()).finish(False, 1, 1, False, len)
