"""Scratch files: session-only files outside the approved set that never join the patch."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import test_phase3
from test_phase2 import FixtureRunner
from test_phase3 import BASE, CFG, DONE, NAME, call, edit

from agent_harness import inside
from agent_harness.benchmarks.phase2 import choice
from agent_harness.benchmarks.pins import ROOTFS_HELPERS
from agent_harness.runtime import helper_digests
from agent_harness.tools import Session

MIXED = "printf 'fn main() {}' > probe.rs; printf '\\377' > blob.bin; cat mine.rs"
STRAY = "printf done > out && exit 125"


def dispatch(session, i, tool, **args):
    return json.loads(session.dispatch(choice(i, tool, **args)))


def collect(root, spec):
    r = subprocess.run(
        [sys.executable, "-I", "-B", inside.__file__, "collect"],
        cwd=root,
        input=json.dumps(spec).encode(),
        capture_output=True,
        check=True,
    )
    return json.loads(r.stdout)


class Collector(unittest.TestCase):
    def test_scratch_mode_returns_text_and_names_the_rest(self):
        with tempfile.TemporaryDirectory() as td:
            Path(td, "a").write_text("ok")
            Path(td, "t.py").write_text("print(1)")
            Path(td, "bin").write_bytes(b"\xff\x00")
            Path(td, "big").write_text("x" * 70000)
            report = collect(td, {"allowed": ["a"], "scratch": True})
            self.assertEqual(report["tree"], {"a": [False, "ok"]})
            self.assertEqual(report["scratch"], {"t.py": [False, "print(1)"]})
            self.assertEqual((report["dropped"], report["more"]), (["big", "bin"], 0))
            self.assertEqual(collect(td, ["a"])["error"], "invalid_snapshot")

    def test_scratch_mode_bounds_count_and_keeps_links_invalid(self):
        with tempfile.TemporaryDirectory() as td:
            for i in range(40):
                Path(td, f"f{i:02}").write_text("x")
            report = collect(td, {"allowed": [], "scratch": True})
            self.assertEqual(len(report["scratch"]), 32)
            self.assertEqual(len(report["dropped"]) + report["more"], 8)
            Path(td, "link").symlink_to("f00")
            self.assertEqual(
                collect(td, {"allowed": [], "scratch": True}), {"error": "invalid_snapshot"}
            )


class Files(unittest.TestCase):
    def setUp(self):
        self.tree = {"a.py": [False, "x = 1\n"], "ro.py": [False, "y = 1\n"]}
        self.s = Session(
            FixtureRunner(), self.tree, {"a.py", "ro.py"}, editable={"a.py"}, scratch=True
        )

    def test_write_read_edit_a_scratch_file(self):
        row = dispatch(self.s, 1, "write_file", path="mine.rs", content="fn main() {}\n")
        self.assertEqual(row["status"], "ok", row)
        self.assertTrue(row["scratch"])
        self.assertIn("not part of your patch", row["content"])
        self.assertIn("fn main", dispatch(self.s, 2, "read_file", path="mine.rs")["content"])
        self.assertEqual(
            dispatch(self.s, 3, "edit_file", path="mine.rs", old="main", new="start")["status"],
            "ok",
        )
        self.assertEqual(self.s.scratch["mine.rs"][1], "fn start() {}\n")
        self.assertEqual(self.s.tree, self.tree)
        self.assertEqual(
            dispatch(self.s, 4, "write_file", path="mine.rs", content="x")["error_code"],
            "already_exists",
        )

    def test_unapproved_reads_and_protected_writes_stay_rejected(self):
        self.assertEqual(dispatch(self.s, 1, "read_file", path="secret.py")["error_code"], "denied")
        self.assertEqual(
            dispatch(self.s, 2, "edit_file", path="secret.py", old="a", new="b")["error_code"],
            "denied",
        )
        self.assertEqual(
            dispatch(self.s, 3, "edit_file", path="ro.py", old="y", new="z")["error_code"],
            "protected_path",
        )
        self.assertEqual(
            dispatch(self.s, 4, "write_file", path="../x", content="x")["error_code"], "unsafe_path"
        )
        self.assertEqual(
            dispatch(self.s, 5, "write_file", path="a.py/x", content="x")["error_code"],
            "scratch_limit",
        )

    def test_limits(self):
        self.assertEqual(
            dispatch(self.s, 1, "write_file", path="big.txt", content="x" * 300000)["error_code"],
            "scratch_limit",
        )
        for i in range(32):
            self.assertEqual(
                dispatch(self.s, 10 + i, "write_file", path=f"s{i}.txt", content="x")["status"],
                "ok",
            )
        self.assertEqual(
            dispatch(self.s, 99, "write_file", path="one_more.txt", content="x")["error_code"],
            "scratch_limit",
        )

    def test_off_by_default(self):
        strict = Session(FixtureRunner(), self.tree, {"a.py", "ro.py"}, editable={"a.py"})
        self.assertEqual(
            dispatch(strict, 1, "write_file", path="mine.rs", content="x")["error_code"], "denied"
        )
        self.assertEqual(dispatch(strict, 2, "bash", command=STRAY)["error_code"], "invalid_tree")


class Shell(unittest.TestCase):
    def test_scratch_files_reach_the_shell_and_strays_do_not_discard(self):
        tree = {"a.py": [False, "x = 1\n"]}
        s = Session(FixtureRunner(), tree, {"a.py"}, scratch=True)
        dispatch(s, 1, "write_file", path="mine.rs", content="scratch content\n")
        row = dispatch(s, 2, "bash", command=MIXED)
        self.assertEqual(row["status"], "ok", row)
        self.assertIn("scratch content", row["content"])
        self.assertNotIn("could not all be kept", row["content"])
        self.assertEqual(set(s.scratch), {"mine.rs", "probe.rs"})
        self.assertEqual(s.tree, tree)
        self.assertIn("fn main", dispatch(s, 3, "read_file", path="probe.rs")["content"])

    def test_stray_text_file_is_kept_not_discarded(self):
        s = Session(FixtureRunner(), {"a.py": [False, "x\n"]}, {"a.py"}, scratch=True)
        row = dispatch(s, 1, "bash", command=STRAY)
        self.assertEqual((row["status"], row["exit_code"]), ("nonzero_exit", 125))
        self.assertEqual(s.scratch, {"out": [False, "done"]})


BUILD = (
    "mkdir -p target/debug && printf '#!/bin/sh\\necho built\\n' > target/debug/app && "
    "chmod +x target/debug/app && printf '\\377\\001' > loose.bin"
)
CHECK = "ls target/debug loose.bin && test -x target/debug/app && od -An -c loose.bin"
RELOCK = "printf changed > lock; echo tests passed; mkdir -p target; printf out > target/x"
LINKED = "ln -s a link; mkdir -p target; printf kept > target/y"


class Carry(unittest.TestCase):
    """Build output and binaries survive from one shell command to the next."""

    def session(self, **kw):
        self.tree = {"a": [False, "x\n"], "lock": [False, "v1\n"]}
        return Session(FixtureRunner(), self.tree, {"a", "lock"}, editable={"a"}, **kw)

    def test_build_output_and_binaries_persist(self):
        s = self.session(scratch=True)
        self.assertEqual(dispatch(s, 1, "bash", command=BUILD)["status"], "ok")
        self.assertTrue(s.carry)
        row = dispatch(s, 2, "bash", command=CHECK)
        self.assertEqual(row["status"], "ok", row)
        self.assertIn("app", row["content"])
        self.assertIn("377 001", row["content"])
        self.assertEqual(s.tree, self.tree)
        self.assertEqual(s.scratch, {})
        listing = dispatch(s, 3, "bash", command="ls")["content"].split()
        self.assertEqual(sorted(listing), ["a", "lock", "loose.bin", "target"])

    def test_strict_sessions_carry_nothing(self):
        s = self.session()
        self.assertIsNone(s.carry)
        self.assertEqual(dispatch(s, 1, "bash", command=BUILD)["error_code"], "invalid_tree")
        self.assertEqual(dispatch(s, 2, "bash", command="ls")["content"].split(), ["a", "lock"])

    def test_read_only_files_are_put_back_and_the_rest_is_kept(self):
        s = self.session(scratch=True)
        row = dispatch(s, 1, "bash", command=RELOCK)
        self.assertEqual(row["status"], "ok", row)
        self.assertIn("tests passed", row["content"])
        self.assertIn("put back as they were: lock.", row["content"])
        self.assertEqual(s.tree, self.tree)
        self.assertEqual(
            dispatch(s, 2, "bash", command="cat target/x; cat lock")["content"], "outv1\n"
        )

    def test_build_output_survives_a_discarded_command(self):
        s = self.session(scratch=True)
        row = dispatch(s, 1, "bash", command=LINKED)
        self.assertEqual(row["error_code"], "invalid_tree")
        self.assertEqual(dispatch(s, 2, "bash", command="cat target/y")["content"], "kept")

    def test_close_drops_the_archive(self):
        s = self.session(scratch=True)
        dispatch(s, 1, "bash", command=BUILD)
        s.close()
        self.assertEqual(s.carry, b"")


class CarryHelper(unittest.TestCase):
    def run_helper(self, root, action, data):
        return subprocess.run(
            [sys.executable, "-I", "-B", inside.__file__, action],
            cwd=root,
            input=data,
            capture_output=True,
            check=True,
        )

    def test_round_trip_skips_links_and_never_replaces_seeded_files(self):
        with tempfile.TemporaryDirectory() as src, tempfile.TemporaryDirectory() as dst:
            Path(src, "a").write_text("approved")
            Path(src, "target").mkdir()
            Path(src, "target/bin").write_bytes(b"\xff\x00bin")
            Path(src, "target/bin").chmod(0o755)
            Path(src, "seeded").write_text("old carry copy")
            Path(src, "link").symlink_to("a")
            out = self.run_helper(src, "carry_out", b'["a"]')
            self.assertEqual(json.loads(out.stderr), {"files": 2, "bytes": 19, "skipped": 0})
            Path(dst, "seeded").write_text("fresh seed")
            done = self.run_helper(dst, "carry_in", out.stdout)
            self.assertEqual(json.loads(done.stdout), {"files": 1})
            self.assertEqual(Path(dst, "target/bin").read_bytes(), b"\xff\x00bin")
            self.assertTrue(Path(dst, "target/bin").stat().st_mode & 0o100)
            self.assertEqual(Path(dst, "seeded").read_text(), "fresh seed")
            self.assertFalse(Path(dst, "a").exists() or Path(dst, "link").exists())

    def test_restore_refuses_paths_outside_the_workspace(self):
        import io
        import tarfile

        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            for name in ("../escape", "/abs", "ok/file"):
                info = tarfile.TarInfo(name)
                info.size = 1
                tar.addfile(info, io.BytesIO(b"x"))
            link = tarfile.TarInfo("sym")
            link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
            tar.addfile(link)
        with tempfile.TemporaryDirectory() as outer:
            work = Path(outer, "work")
            work.mkdir()
            done = self.run_helper(work, "carry_in", buf.getvalue())
            self.assertEqual(json.loads(done.stdout), {"files": 1})
            self.assertEqual(sorted(p.name for p in Path(outer).iterdir()), ["work"])
            self.assertEqual(
                sorted(str(p.relative_to(work)) for p in work.rglob("*")), ["ok", "ok/file"]
            )
            self.assertFalse(Path("/abs").exists())


class RootfsPin(unittest.TestCase):
    def test_pinned_rootfs_was_built_from_the_current_helpers(self):
        # If this fails, rebuild the rootfs (python3 -m agent_harness phase2) and update
        # PIN["rootfs_sha256"] and ROOTFS_HELPERS in agent_harness/benchmarks/pins.py.
        self.assertEqual(helper_digests(), ROOTFS_HELPERS)


class Attempt(unittest.TestCase):
    setUp = test_phase3.Gates.setUp
    play = test_phase3.Gates.play

    def test_scratch_file_is_allowed_and_left_out_of_the_patch(self):
        write = call(1, "write_file", path="my_test.py", content="print('probe')\n")
        r = self.play([write, call(2, path="my_test.py"), edit(3), DONE], CFG, BASE)
        self.assertEqual(r["status"], "verified", r)
        self.assertEqual(r["changed_paths"], [NAME])
        self.assertNotIn("my_test.py", (self.out / "changes.patch").read_text())
        self.assertFalse([e for e in self.events if e["kind"] == "rejected"])

    def test_config_can_turn_scratch_off(self):
        write = call(1, "write_file", path="my_test.py", content="x\n")
        self.play([write, edit(2), DONE], dict(CFG, scratch=False), BASE)
        self.assertEqual([e["code"] for e in self.events if e["kind"] == "rejected"], ["denied"])


if __name__ == "__main__":
    unittest.main()
