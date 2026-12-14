"""Dogfood v1.1 fixes: CRLF edits and denied-path handling."""

import json
import unittest

import test_phase3
from test_phase2 import FixtureRunner
from test_phase3 import BASE, CFG, DONE, call, edit

from agent_harness import agent
from agent_harness.benchmarks.phase2 import choice
from agent_harness.schema import Reject, nearest
from agent_harness.tools import Session, match_line_endings

CRLF = "def f():\r\n    return 1\r\n\r\ndef g():\r\n    return 2\r\n"


def dispatch(session, i, tool, **args):
    return json.loads(session.dispatch(choice(i, tool, **args)))


class LineEndings(unittest.TestCase):
    def session(self, text):
        self.runner = FixtureRunner()
        return Session(self.runner, {"m.py": [False, text]}, {"m.py"})

    def test_lf_edit_applies_to_crlf_file(self):
        s = self.session(CRLF)
        row = dispatch(
            s,
            1,
            "edit_file",
            path="m.py",
            old="def f():\n    return 1\n",
            new="def f():\n    return 3\n",
        )
        self.assertEqual(row["status"], "ok", row)
        self.assertNotIn("\r", row["content"])
        self.assertEqual(s.tree["m.py"][1], CRLF.replace("return 1", "return 3"))
        self.assertGreater(self.runner.starts, 0)

    def test_single_line_and_exact_edits_unchanged(self):
        s = self.session(CRLF)
        self.assertEqual(
            dispatch(s, 1, "edit_file", path="m.py", old="return 2", new="return 4")["status"], "ok"
        )
        self.assertEqual(s.tree["m.py"][1], CRLF.replace("return 2", "return 4"))
        lf = {"m.py": [False, "a\nb\n"]}
        args = dict(path="m.py", old="a\nb", new="c")
        self.assertIs(match_line_endings(lf, "edit_file", args), args)

    def test_mixed_file_gets_hint_not_translation(self):
        mixed = "a\r\nb\nc\r\n"
        args = dict(path="m.py", old="a\nb", new="x")
        self.assertIs(match_line_endings({"m.py": [False, mixed]}, "edit_file", args), args)
        row = dispatch(self.session(mixed), 1, "edit_file", **args)
        self.assertEqual(row["error_code"], "no_match")
        self.assertIn("CRLF", row["content"])
        self.assertIn("mixed with LF", row["content"])

    def test_new_text_with_crlf_is_not_doubled(self):
        s = self.session(CRLF)
        row = dispatch(
            s, 1, "edit_file", path="m.py", old="def g():\n", new="def h():\r\n    pass\n"
        )
        self.assertEqual(row["status"], "ok", row)
        self.assertNotIn("\r\r", s.tree["m.py"][1])
        self.assertIn("def h():\r\n    pass\r\n", s.tree["m.py"][1])


class Denials(unittest.TestCase):
    def test_nearest(self):
        allowed = {"reference_corpus/resilience.py", "dica/core.py", "tests/test_x.py"}
        self.assertEqual(
            nearest("resilience.py", allowed), " Did you mean reference_corpus/resilience.py?"
        )
        self.assertIn(
            "Approved paths: dica/core.py, reference_corpus/resilience.py",
            nearest("zz.py", allowed),
        )
        many = {f"f{i:02}.py" for i in range(12)}
        self.assertIn("and 4 more.", nearest("x.py", many))
        self.assertEqual(nearest("x.py", set()), "")

    def test_dispatch_names_approved_path(self):
        s = Session(FixtureRunner(), {"pkg/r.py": [False, "x\n"]}, {"pkg/r.py"})
        row = dispatch(s, 1, "read_file", path="r.py")
        self.assertEqual(row["error_code"], "denied")
        self.assertIn("Did you mean pkg/r.py?", row["content"])

    def test_breaker_counts_denials_separately(self):
        b = agent.Breaker()
        for _ in range(2):
            b.rejected(Reject("invalid_json", "x"))
        for _ in range(4):
            msg = b.rejected(
                Reject("denied", "Path is outside the approved file set. Did you mean a?")
            )
            self.assertIn("Did you mean a?", msg["content"])
        with self.assertRaises(agent.Stop) as stop:
            b.rejected(Reject("denied", "x"))
        self.assertEqual(str(stop.exception), "five denied paths")
        with self.assertRaises(agent.Stop):
            b.rejected(Reject("invalid_json", "x"))


class DeniedAttempt(unittest.TestCase):
    setUp = test_phase3.Gates.setUp
    play = test_phase3.Gates.play

    def test_three_denials_do_not_stall(self):
        bad = [call(i, path="elsewhere.py") for i in (1, 2, 3)]
        r = self.play([*bad, call(4), edit(5), DONE], CFG, BASE)
        self.assertEqual(r["status"], "verified", r)
        hint = self.model.requests[1]["messages"][-1]["content"]
        self.assertIn("Approved paths:", hint)


if __name__ == "__main__":
    unittest.main()


class MismatchHints(unittest.TestCase):
    def miss(self, text, old):
        s = Session(FixtureRunner(), {"m.py": [False, text]}, {"m.py"})
        row = dispatch(s, 1, "edit_file", path="m.py", old=old, new="x")
        self.assertEqual(row["error_code"], "no_match")
        return row["content"]

    def test_doubled_backslashes_are_named(self):
        text = 'PATTERN = re.compile(r"(\\w+)=\\S+")\n'
        content = self.miss(text, 'r"(\\\\w+)=\\\\S+"')
        self.assertIn("doubles backslashes", content)

    def test_whitespace_difference_is_named(self):
        text = "def f():\n\treturn 1  \n"
        content = self.miss(text, "def f():\n    return 1\n")
        self.assertIn("spaces, tabs or trailing blanks", content)

    def test_crlf_only_difference_gets_no_whitespace_hint(self):
        content = self.miss("a\r\nb\nc\r\n", "a\nb\nc")
        self.assertIn("CRLF", content)
        self.assertNotIn("spaces, tabs", content)

    def test_unrelated_text_gets_no_reason(self):
        content = self.miss("def f():\n    return 1\n", "def g():")
        self.assertNotIn("backslashes", content)
        self.assertNotIn("spaces, tabs", content)
