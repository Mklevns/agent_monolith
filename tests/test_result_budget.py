"""Results use a larger size limit while the context has room for more of them."""

import json
import unittest

import test_phase3
from test_phase2 import FixtureRunner
from test_phase3 import CFG, DONE, NAME, SRC, call, edit

from agent_harness.benchmarks.phase2 import choice
from agent_harness.output import (
    CHARS,
    LARGE_CHARS,
    LARGE_TOKENS,
    TOKENS,
    Budget,
    clip,
    limits,
    result,
)
from agent_harness.tools import Session

BIG = "".join(f"line {i:05} of a long source file\n" for i in range(2000))


class Limits(unittest.TestCase):
    def test_plain_counters_keep_the_standard_limit(self):
        self.assertEqual(limits(len), (CHARS, TOKENS))
        budget = Budget(len)
        self.assertEqual(limits(budget), (CHARS, TOKENS))
        budget.allow(True)
        self.assertEqual(limits(budget), (LARGE_CHARS, LARGE_TOKENS))
        budget.allow(False)
        self.assertEqual(limits(budget), (CHARS, TOKENS))

    def test_clip_follows_the_budget(self):
        count = lambda text: len(text) // 4  # noqa: E731
        row = result(content="x" * 40000)
        small = clip(row, Budget(count))
        large = clip(row, Budget(count, LARGE_CHARS, LARGE_TOKENS))
        self.assertLess(len(small["content"]), CHARS)
        self.assertGreater(len(large["content"]), 3 * len(small["content"]))
        self.assertLessEqual(len(large["content"]), LARGE_CHARS)


class Reads(unittest.TestCase):
    def read(self, budget, **args):
        session = Session(FixtureRunner(), {"big.txt": [False, BIG]}, {"big.txt"}, counter=budget)
        return json.loads(session.dispatch(choice(1, "read_file", path="big.txt", **args)))

    def test_large_budget_returns_more_lines_per_read(self):
        count = lambda text: len(text) // 4  # noqa: E731
        small = self.read(Budget(count))
        large = self.read(Budget(count, LARGE_CHARS, LARGE_TOKENS))
        self.assertTrue(small["truncated"] and large["truncated"])
        self.assertGreater(large["next"]["start"], 3 * small["next"]["start"])
        resumed = self.read(Budget(count, LARGE_CHARS, LARGE_TOKENS), **large["next"])
        self.assertTrue(resumed["content"].startswith(f"{large['next']['start']} | "))

    def test_shell_output_follows_the_budget(self):
        runner = FixtureRunner()
        count = lambda text: len(text) // 4  # noqa: E731
        sizes = []
        for budget in (Budget(count), Budget(count, LARGE_CHARS, LARGE_TOKENS)):
            session = Session(runner, {"a": [False, "x"]}, {"a"}, counter=budget)
            row = json.loads(session.dispatch(choice(1, "bash", command=NOISE)))
            self.assertTrue(row["truncated"])
            sizes.append(len(row["content"]))
        self.assertGreater(sizes[1], 3 * sizes[0])


NOISE = "python3 -c 'print(chr(120)*2200000)'"


class Attempt(unittest.TestCase):
    setUp = test_phase3.Gates.setUp
    play = test_phase3.Gates.play

    def run_with_prompt_size(self, count):
        base = {NAME: [False, SRC], "big.txt": [False, BIG]}
        cfg = dict(CFG, allowed=[NAME, "big.txt"])
        seen = {}

        def factory(*args, **kwargs):
            seen["session"] = Session(*args, **kwargs)
            return seen["session"]

        try:
            self.play(
                [call(1, path="big.txt"), edit(2), DONE], cfg, base, count, session_factory=factory
            )
        except Exception:
            pass
        return len(json.loads(self.model.requests[1]["messages"][-1]["content"])["content"])

    def test_limit_shrinks_when_the_context_is_nearly_full(self):
        roomy = self.run_with_prompt_size(800)
        tight = self.run_with_prompt_size(32768 - 2048 - 512 - 1200 - 128 - LARGE_TOKENS)
        # The scripted tokenizer counts one token per character.
        self.assertGreater(roomy, TOKENS)
        self.assertLessEqual(roomy, LARGE_TOKENS)
        self.assertLessEqual(tight, TOKENS)


if __name__ == "__main__":
    unittest.main()
