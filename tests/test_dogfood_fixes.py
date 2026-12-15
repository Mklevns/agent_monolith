"""Dogfood v1.1 fixes: CRLF edits and denied-path handling."""

import copy
import json
import unittest

import test_phase3
from test_phase2 import FixtureRunner
from test_phase3 import BASE, CFG, DONE, call, edit

from agent_harness import agent
from agent_harness.benchmarks.phase2 import choice
from agent_harness.prompt import drop_reasoning, request, user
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


class MismatchHints(unittest.TestCase):
    def miss(self, text, old):
        s = Session(FixtureRunner(), {"m.py": [False, text]}, {"m.py"})
        row = dispatch(s, 1, "edit_file", path="m.py", old=old, new="x")
        self.assertEqual(row["error_code"], "no_match")
        return row["content"]

    def test_doubled_backslashes_are_named(self):
        # Two copies make the repair ambiguous, so the model gets the hint instead.
        text = 'P = re.compile(r"(\\w+)=\\S+")\nQ = re.compile(r"(\\w+)=\\S+")\n'
        content = self.miss(text, 'r"(\\\\w+)=\\\\S+"')
        self.assertIn("escaped like a string literal", content)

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
        self.assertNotIn("escaped", content)
        self.assertNotIn("lines up", content)
        self.assertNotIn("spaces, tabs", content)

    def test_escaped_newlines_and_quotes_with_blank_drift(self):
        one = 'def f():\n    x = "a"\n    \n    return x\n'
        # Two copies make the repair ambiguous, so the model gets the hint instead.
        content = self.miss(one + one, 'def f():\\n    x = \\"a\\"\\n\\n    return x')
        self.assertIn("escaped like a string literal", content)
        self.assertIn("It also differs in spaces", content)

    def test_typo_points_at_line(self):
        content = self.miss("a = [1, 2]\nb = 3\nc = 4\n", "a = [1, 2>\nb = 3")
        self.assertIn("differs at line 1", content)
        self.assertIn("'a = [1, 2]'", content)

    def test_reordered_lines_point_at_first_departure(self):
        content = self.miss("x = 1\ny = 2\nz = 3\n", "x = 1\nz = 3")
        self.assertIn("differs at line 2", content)
        self.assertIn("'y = 2'", content)


class Repairs(unittest.TestCase):
    def edit(self, text, old, new):
        s = Session(FixtureRunner(), {"m.py": [False, text]}, {"m.py"})
        row = dispatch(s, 1, "edit_file", path="m.py", old=old, new=new)
        return row, s.tree["m.py"][1]

    def test_escaped_quotes_are_repaired(self):
        text = 'def f():\n    """Doc."""\n    return 1\n'
        row, after = self.edit(text, '\\"\\"\\"Doc.\\"\\"\\"', '\\"\\"\\"Better.\\"\\"\\"')
        self.assertEqual(row["status"], "ok", row)
        self.assertIn("undid one level of string escaping", row["content"])
        self.assertEqual(after, text.replace("Doc.", "Better."))

    def test_escaped_newlines_are_repaired(self):
        text = "a = 1\nb = 2\n"
        row, after = self.edit(text, "a = 1\\nb = 2", "a = 1\\nb = 3")
        self.assertEqual(row["status"], "ok", row)
        self.assertEqual(after, "a = 1\nb = 3\n")

    def test_line_numbers_are_repaired(self):
        text = "x = 1\ny = 2\nz = 3\n"
        row, after = self.edit(text, "2 | y = 2\n3 | z = 3", "y = 20\nz = 3")
        self.assertEqual(row["status"], "ok", row)
        self.assertIn("line numbers", row["content"])
        self.assertEqual(after, "x = 1\ny = 20\nz = 3\n")

    def test_ambiguous_repair_is_refused(self):
        text = 'a = "x"\nb = "x"\n'
        row, after = self.edit(text, '\\"x\\"', '"y"')
        self.assertEqual(row["error_code"], "no_match")
        self.assertEqual(after, text)

    def test_matching_edit_is_untouched(self):
        text = 's = "a\\nb"\n'
        row, after = self.edit(text, '"a\\nb"', '"a\\tb"')
        self.assertEqual(row["status"], "ok", row)
        self.assertNotIn("harness", row["content"])
        self.assertEqual(after, 's = "a\\tb"\n')

    def test_escaped_text_with_trailing_blank_drift_is_repaired(self):
        text = 'def f():\n    x = "a"   \n    \n    return x\n'
        old = 'x = \\"a\\"\\n\\n    return x'
        row, after = self.edit(text, old, 'x = \\"b\\"\\n\\n    return x')
        self.assertEqual(row["status"], "ok", row)
        self.assertIn("trailing spaces", row["content"])
        self.assertEqual(after, 'def f():\n    x = "b"\n\n    return x\n')

    def test_ambiguous_blank_span_is_refused(self):
        text = "a = 1  \nb = 2\na = 1\nb = 2 \n"
        row, after = self.edit(text, "a = 1\nb = 2\n", "c = 3\n")
        self.assertEqual(row["error_code"], "no_match")
        self.assertEqual(after, text)

    def test_single_line_blank_drift_is_not_repaired(self):
        text = "a = 1  \n"
        row, _ = self.edit(text, "a = 1 ", "a = 2")
        self.assertEqual(row["status"], "ok", row)  # exact substring, untouched
        row, after = self.edit("a  = 1\n", "a = 1", "a = 2")
        self.assertEqual(row["error_code"], "no_match")

    def test_real_code_in_new_is_not_unescaped(self):
        text = "def f(s):\n    return s.endswith('/')\n"
        old = "return s.endswith(\\'/\\')"
        new = "return s.endswith('\\\\')"
        row, after = self.edit(text, old, new)
        self.assertEqual(row["status"], "ok", row)
        self.assertEqual(after, "def f(s):\n    return s.endswith('\\\\')\n")
        compile(after, "m.py", "exec")

    def test_repair_that_breaks_python_is_refused(self):
        text = "x = 1\ny = 2\n"
        row, after = self.edit(text, "x = 1\\ny = 2", "x = (\\ny = 2")
        self.assertEqual(row["error_code"], "no_match")
        self.assertEqual(after, text)

    def test_repair_on_crlf_file(self):
        text = "a = 1\r\nb = 2\r\n"
        row, after = self.edit(text, "a = 1\\nb = 2", "a = 1\\nb = 5")
        self.assertEqual(row["status"], "ok", row)
        self.assertEqual(after, "a = 1\r\nb = 5\r\n")


class NoThinking(unittest.TestCase):
    setUp = test_phase3.Gates.setUp
    play = test_phase3.Gates.play

    def test_default_request_is_unchanged(self):
        body = request([user("x")], 5)
        self.assertNotIn("chat_template_kwargs", body)
        r = self.play([call(1), edit(2), DONE])
        self.assertEqual(r["status"], "verified", r)
        self.assertTrue(all("chat_template_kwargs" not in b for b in self.model.requests))

    def test_reasoning_is_dropped_and_template_asked_to_skip_it(self):
        def thinking(item):
            item = copy.deepcopy(item)
            item["message"]["reasoning_content"] = "Let me look at the file."
            return item

        items = [thinking(call(1)), thinking(edit(2)), thinking(DONE)]
        r = self.play(items, dict(CFG, no_thinking=True))
        self.assertEqual(r["status"], "verified", r)
        for body in self.model.requests:
            self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": False})
            for m in body["messages"]:
                self.assertNotIn("reasoning_content", m)
        dropped = [e for e in self.events if e["kind"] == "reasoning_dropped"]
        self.assertEqual(len(dropped), 3)
        self.assertEqual(dropped[0]["chars"], len("Let me look at the file."))

    def test_reasoning_still_rejected_without_option(self):
        item = copy.deepcopy(call(1))
        item["message"]["reasoning_content"] = "hmm"
        r = self.play([item, item, item, call(4), edit(5), DONE])
        self.assertEqual(r["status"], "stalled", r)
        self.assertIn("invalid_envelope", json.dumps(self.events))
        self.assertIsNone(drop_reasoning({"choices": []}))


if __name__ == "__main__":
    unittest.main()
