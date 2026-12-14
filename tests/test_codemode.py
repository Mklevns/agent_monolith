"""Arm B bridge: scripted checks only, no model and no Podman."""

import json
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_phase2 import FixtureRunner  # noqa: E402

from agent_harness.agent import Breaker, Stop, classify
from agent_harness.benchmarks.phase2 import choice
from agent_harness.codemode import MAX_CALLS, CodeSession
from agent_harness.journal import Journal, recover
from agent_harness.output import CHARS, wire
from agent_harness.schema import CODE_SPECS, Reject
from agent_harness.tools import Session

ALLOWED = {"a.py", "b.py", "ro.py"}
EDITABLE = {"a.py", "b.py"}
TREE = {"a.py": [False, "x = 1\n"], "b.py": [False, "y = 2\n"], "ro.py": [False, "z = 3\n"]}


class ScriptRunner(FixtureRunner):
    """Runs the script client as a local process in place of the script container."""

    env = {"PATH": "/usr/bin:/bin"}

    def container(self, *args, marker=True, seed_tree=None):
        return super().container(*args, seed_tree=seed_tree)

    def script_argv(self, name):
        assert name == "fixture"
        return [sys.executable, "-I", "-B", "-c"]


class Bridge(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name) / "run"
        self.journal = Journal(self.root, TREE, "task", dict(allowed=sorted(ALLOWED)))
        self.s = CodeSession(ScriptRunner(), TREE, ALLOWED, editable=EDITABLE)
        self.s.journal = self.journal
        self.n = 0

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self, script, **kw):
        self.n += 1
        return json.loads(self.s.dispatch(choice(self.n, "run_script", script=script, **kw)))

    def events(self, *kinds):
        rows = [json.loads(line) for line in (self.root / "events.jsonl").read_text().splitlines()]
        return [r for r in rows if not kinds or r["kind"] in kinds]

    def test_policy_parity_with_direct_calls(self):
        direct = Session(FixtureRunner(), TREE, ALLOWED, editable=EDITABLE)
        cases = [
            ("read_file", dict(path="../etc/passwd")),
            ("read_file", dict(path="secret.py")),
            ("edit_file", dict(path="ro.py", old="z", new="w")),
            ("read_file", dict(path="a.py")),
            ("write_file", dict(path="a.py", content="dup")),
        ]
        script = "result = [tools.%s(**a) for t, a in []]\nresult = []\n" % "read_file"
        for tool, args in cases:
            script += f"result.append(tools.{tool}(**{args!r}))\n"
        row = self.run_script(script)
        self.assertEqual(row["status"], "ok", row)
        bridged = json.loads(row["content"])
        for i, ((tool, args), got) in enumerate(zip(cases, bridged)):
            want = json.loads(direct.dispatch(choice(100 + i, tool, **args)))
            self.assertEqual(
                (got["status"], got.get("error_code")),
                (want["status"], want.get("error_code")),
                tool,
            )
            self.assertEqual(got, want)
        self.assertEqual(self.s.tree, TREE)

    def test_bridged_edit_updates_tree_and_journal(self):
        row = self.run_script(
            "result = tools.edit_file(path='a.py', old='x = 1', new='x = 2')['status']"
        )
        self.assertEqual(
            (row["status"], row["content"], row["workspace_changed"]), ("ok", '"ok"', True)
        )
        self.assertEqual(self.s.tree["a.py"][1], "x = 2\n")
        outcome = self.events("bridge_outcome")[0]
        self.assertTrue((self.root / "trees" / outcome["tree"]).exists())
        script = (self.root / "blobs" / self.events("script_begin")[0]["script_sha256"]).read_text()
        self.assertIn("tools.edit_file", script)
        args = self.events("bridge_intent")[0]["arguments"]
        self.assertEqual(json.loads((self.root / "blobs" / args).read_text())["new"], "x = 2")

    def test_nested_and_unknown_tools_are_rejected(self):
        row = self.run_script(
            "result = [tools.run_script(script='1')['error_code'], tools.nope()['error_code'],"
            " tools.search_tools(query='x')['error_code']]"
        )
        self.assertEqual(json.loads(row["content"]), ["unknown_tool"] * 3)

    def test_partial_trace_survives_script_exception(self):
        row = self.run_script(
            "tools.read_file(path='a.py')\ntools.read_file(path='b.py')\nraise ValueError('boom')"
        )
        self.assertEqual(
            (row["status"], row["error_code"], row["calls"]), ("error", "script_error", 2)
        )
        self.assertIn("boom", row["content"])
        kinds = [
            e["kind"]
            for e in self.events("script_begin", "bridge_intent", "bridge_outcome", "script_end")
        ]
        self.assertEqual(
            kinds, ["script_begin"] + ["bridge_intent", "bridge_outcome"] * 2 + ["script_end"]
        )
        self.assertEqual(self.events("script_end")[0]["calls"], 2)

    def test_partial_trace_survives_timeout(self):
        row = self.run_script(
            "tools.edit_file(path='a.py', old='x = 1', new='x = 5')\nwhile True: pass", timeout_s=2
        )
        self.assertEqual(
            (row["status"], row["error_code"], row["calls"]), ("timeout", "script_timeout", 1)
        )
        self.assertEqual(
            self.s.tree["a.py"][1], "x = 5\n"
        )  # confirmed bridged work is kept, like a direct call
        self.assertEqual(len(self.events("bridge_outcome")), 1)
        self.assertEqual(self.events("script_end")[0]["status"], "timeout")

    def test_crash_mid_script_recovers_as_unknown(self):
        # The loop records the outer intent; bridge events must not confuse recovery.
        self.journal.intent("call_x", "run_script", {"script": "..."}, 1)
        self.run_script("tools.read_file(path='a.py')")
        self.assertEqual(recover(self.root, write_patch=False)["status"], "unknown_execution_state")

    def test_hard_output_cap(self):
        row = self.run_script("result = 'x' * 2_000_000")
        self.assertTrue(row["truncated"])
        self.assertLessEqual(len(wire(row)), CHARS)
        end = self.events("script_end")[0]
        self.assertGreater(end["result_bytes"], 1_000_000)
        self.assertLessEqual(end["returned_chars"], CHARS)

    def test_noisy_stdout_is_capped(self):
        row = self.run_script("print('y' * 100000)\nresult = 1")
        self.assertLessEqual(len(wire(row)), CHARS)
        self.assertEqual(row["status"], "ok")

    def test_call_limit(self):
        row = self.run_script(
            f"result = [tools.read_file(path='a.py')['status'] for _ in range({MAX_CALLS + 5})]"
        )
        self.assertTrue(row["call_limit_hit"])
        self.assertEqual(row["calls"], MAX_CALLS)
        self.assertEqual(json.loads(row["content"]).count("error"), 5)

    def test_malformed_scripts(self):
        row = self.run_script("def (")
        self.assertEqual((row["error_code"], row["calls"]), ("script_error", 0))
        row = self.run_script("import os\nos._exit(9)")
        self.assertEqual(row["error_code"], "script_crashed")
        row = self.run_script(
            "import sys\nsys.__stdout__.write('not json\\n'); sys.__stdout__.flush()\nresult=1"
        )
        self.assertEqual(row["error_code"], "bridge_protocol")
        row = self.run_script(
            'import sys\nsys.__stdout__.write(\'{"op":"call","tool":1}\\n\'); sys.__stdout__.flush()\n'
            "result = sys.stdin.readline()"
        )
        self.assertEqual(row["status"], "ok")
        self.assertIn("invalid_call", row["content"])
        self.assertTrue(self.s.closed is False)

    def test_search_tools(self):
        row = json.loads(self.s.dispatch(choice(900, "search_tools", query="edit")))
        names = [f["name"] for f in json.loads(row["content"])]
        self.assertEqual(names, ["edit_file"])
        self.assertIn("parameters", json.loads(row["content"])[0])

    def test_code_arm_exposes_only_code_tools(self):
        self.assertEqual(
            json.loads(self.s.dispatch(choice(901, "read_file", path="a.py")))["error_code"],
            "unknown_tool",
        )
        good = dict(choices=[json.loads(choice(902, "run_script", script="result=1"))])
        self.assertEqual(classify(good, set(), ALLOWED, specs=CODE_SPECS)[1][3], "run_script")
        with self.assertRaises(Reject):
            classify(
                dict(choices=[json.loads(choice(903, "bash", command="true"))]),
                set(),
                ALLOWED,
                specs=CODE_SPECS,
            )

    def test_runner_error_inside_script_stops_session(self):
        def boom(*a, **k):
            raise RuntimeError("podman gone")

        self.s.runner.pod = boom
        row = self.run_script("result = tools.bash(command='true')")
        self.assertEqual(row["status"], "runner_error")
        self.assertTrue(self.s.closed)
        self.assertIn("podman gone", self.s.failure)

    def test_multi_edit_script_recovery_confirms_intermediate_checkpoints(self):
        script = (
            "tools.edit_file(path='a.py', old='x = 1', new='x = 2')\n"
            "tools.edit_file(path='b.py', old='y = 2', new='y = 9')\n"
            "result = 'done'"
        )
        self.journal.intent("m2-1", "run_script", {"script": script}, 1)
        row = self.run_script(script)
        self.assertEqual(row["status"], "ok")
        self.journal.outcome(self.s.tree, row, tool_us=10)
        saved = recover(self.root, write_patch=False)
        self.assertEqual(saved["unconfirmed_checkpoints"], [])
        self.assertEqual(saved["changed_paths"], ["a.py", "b.py"])

    def test_mid_script_crash_keeps_intermediate_checkpoint_unconfirmed(self):
        script = "tools.edit_file(path='a.py', old='x = 1', new='x = 7')\nresult = 1"
        self.journal.intent("m2-1", "run_script", {"script": script}, 1)
        self.run_script(script)
        saved = recover(self.root, write_patch=False)
        self.assertEqual(saved["status"], "unknown_execution_state")
        self.assertEqual(saved["changed_paths"], [])
        self.assertEqual(len(saved["unconfirmed_checkpoints"]), 1)

    def test_escaped_stdout_does_not_crash_session(self):
        for expr in (r'print("\x1b" * 800)', r'print("\u009b" * 800)'):
            row = self.run_script(f"{expr}\nresult = 'ok'")
            self.assertEqual(row["status"], "ok", row)
            self.assertFalse(self.s.closed)
            self.assertNotIn("stdout", row)
            self.assertTrue(row["truncated"])
            self.assertLessEqual(len(wire(row)), CHARS)

    def test_converse_nonblocking_stdin_respects_timeout(self):
        flood = (
            "import json, os, time\n"
            "frame = (json.dumps({'op': 'call', 'tool': 'read_file', 'args': {'path': 'a.py'}}) + '\\n').encode()\n"
            "for _ in range(300):\n"
            "    os.write(3, frame)\n"
            "time.sleep(5)\n"
        )
        started = time.monotonic()
        row = self.run_script(flood, timeout_s=1)
        elapsed = time.monotonic() - started
        self.assertEqual(row["status"], "timeout", row)
        self.assertEqual(row["error_code"], "script_timeout")
        self.assertLess(elapsed, 4.0)

    def test_code_session_uses_injected_clock(self):
        session = CodeSession(
            ScriptRunner(), TREE, ALLOWED, editable=EDITABLE, deadline=10.0, clock=lambda: 10.0
        )
        row = json.loads(session.dispatch(choice(1, "run_script", script="result = 1")))
        self.assertEqual(row["error_code"], "budget_exhausted")

    def test_breaker_handles_code_mode_tools(self):
        for tool, args in (
            ("run_script", {"script": "raise RuntimeError('x')"}),
            ("search_tools", {"query": "edit"}),
        ):
            breaker = Breaker()
            fail = {"status": "error", "error_code": "script_error", "content": "boom"}
            self.assertIsNone(breaker.observe(tool, args, fail))
            hint = breaker.observe(tool, args, fail)
            self.assertIsInstance(hint, dict)
            self.assertEqual(hint["role"], "user")
            with self.assertRaises(Stop) as stopped:
                breaker.observe(tool, args, fail)
            self.assertEqual(stopped.exception.status, "stalled")


if __name__ == "__main__":
    unittest.main()
