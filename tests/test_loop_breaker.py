"""Loop breaker: deterministic notice first, bounded temperature fallback second, safe stop third."""

import json
import unittest

import test_phase3
from test_phase3 import BASE, CFG, DONE, NAME, call, edit

from agent_harness.benchmarks.phase2 import choice


def bash(i, command="true"):
    return json.loads(choice(i, "bash", command=command))


def read(i, **args):
    return json.loads(choice(i, "read_file", path=NAME, **args))


# The temperature fallback is off by default. These settings switch it on.
FALLBACK = dict(CFG, loop_breaker=dict(max_fallbacks=2))


class Loop(unittest.TestCase):
    setUp = test_phase3.Gates.setUp
    play = test_phase3.Gates.play

    def kinds(self, prefix="loop_"):
        return [e["kind"] for e in self.events if e["kind"].startswith(prefix)]

    def sampling(self):
        return [(b["temperature"], b["seed"]) for b in self.model.requests]

    def test_stage_1_answers_the_repeat_without_running_it(self):
        r = self.play([call(1), call(2), edit(3), DONE], CFG, BASE)
        self.assertEqual(r["status"], "verified", r)
        self.assertEqual(self.runner.starts, 1)  # only the edit reached the sandbox
        notice = json.loads(self.model.requests[2]["messages"][-1]["content"])
        first = json.loads(self.model.requests[1]["messages"][-1]["content"])
        self.assertEqual((notice["status"], notice["repeat_of"]), ("repeat", 1))
        self.assertIn("same call as request 1", notice["content"])
        self.assertIn("take a different approach", notice["content"])
        self.assertIn(first["content"], notice["content"])
        self.assertEqual(
            r["loop_breaker"], dict(detected=1, mutations=1, fallbacks=[], stopped=False)
        )
        self.assertEqual((r["loop_breaker_used"], r["clean"]), (False, True))
        self.assertEqual(self.kinds(), ["loop_detected", "loop_mutation"])
        self.assertEqual(set(self.sampling()), {(0, 42)})

    def test_stage_2_regenerates_once_above_temperature_0_with_the_notice_in_context(self):
        r = self.play([call(1), call(2), call(3), edit(4), DONE], FALLBACK, BASE)
        self.assertEqual(r["status"], "verified", r)
        self.assertEqual(self.sampling(), [(0, 42), (0, 42), (0, 42), (0.4, 43), (0, 42)])
        third, fourth = self.model.requests[2], self.model.requests[3]
        self.assertEqual(third["messages"], fourth["messages"])  # discarded reply left no trace
        self.assertIn("Not run again", fourth["messages"][-1]["content"])
        self.assertEqual(
            r["loop_breaker"]["fallbacks"], [dict(request=4, temperature=0.4, seed=43)]
        )
        self.assertEqual((r["loop_breaker_used"], r["clean"]), (True, False))
        self.assertEqual(
            self.kinds(), ["loop_detected", "loop_mutation", "loop_detected", "loop_fallback"]
        )
        requests = [e for e in self.events if e["kind"] == "request"]
        self.assertEqual([(e["temperature"], e["seed"]) for e in requests], self.sampling())
        discarded = [e for e in self.events if e["kind"] == "loop_detected"][1]
        self.assertTrue((self.out / "blobs" / discarded["message"]).exists())

    def test_second_fallback_uses_its_own_seed_then_stage_3_stops(self):
        r = self.play([call(i) for i in range(1, 6)] + [DONE], FALLBACK, BASE)
        self.assertEqual((r["status"], r["generation_reason"]), ("stalled", "repetition"))
        self.assertEqual(r["requests"], 5)
        self.assertEqual(self.sampling(), [(0, 42), (0, 42), (0, 42), (0.4, 43), (0.4, 44)])
        self.assertEqual([f["seed"] for f in r["loop_breaker"]["fallbacks"]], [43, 44])
        self.assertTrue(r["loop_breaker"]["stopped"])
        self.assertEqual(r["stop_class"], "harness_stop")
        self.assertEqual(self.kinds()[-2:], ["loop_detected", "loop_stop"])

    def test_stop_runs_the_early_check_on_confirmed_work(self):
        cfg = dict(FALLBACK, feature="verify_on_stop", stage="test")
        self.runner.journal = self.root / "active"
        r = self.play([edit(1)] + [call(i) for i in range(2, 7)], cfg, BASE)
        self.assertEqual(
            (r["generation_status"], r["generation_reason"]), ("stalled", "repetition")
        )
        self.assertEqual(r["status"], "verified", r)
        self.assertTrue(r["early_check"])
        self.assertFalse(r["clean"])

    def test_cycle_of_two_calls_is_detected(self):
        r = self.play([call(1), bash(2), call(3), bash(4), edit(5), DONE], FALLBACK, BASE)
        self.assertEqual(r["status"], "verified", r)
        self.assertEqual(r["loop_breaker"]["detected"], 2)
        self.assertEqual(self.sampling()[4], (0.4, 43))

    def test_no_repeat_after_the_tree_or_scratch_changes(self):
        r = self.play([call(1), edit(2), call(3), DONE], CFG, BASE)
        self.assertEqual(r["loop_breaker"]["detected"], 0)
        write = json.loads(choice(2, "write_file", path="probe.py", content="x\n"))
        r = self.play([call(1), write, call(3), edit(4), DONE], CFG, BASE)
        self.assertEqual((r["status"], r["loop_breaker"]["detected"]), ("verified", 0))

    def test_another_shell_command_forgets_earlier_shell_results(self):
        r = self.play([bash(1), bash(2, "exit 126"), bash(3), edit(4), DONE], CFG, BASE)
        self.assertEqual((r["status"], r["loop_breaker"]["detected"]), ("verified", 0))
        r = self.play([bash(1), call(2), bash(3), edit(4), DONE], CFG, BASE)
        self.assertEqual(r["loop_breaker"]["detected"], 1)

    def test_three_fresh_calls_disarm_the_breaker(self):
        items = [call(1), call(2), read(3, start=2), read(4, start=3), read(5, start=2, end=2)]
        r = self.play(items + [call(6), edit(7), DONE], CFG, BASE)
        self.assertEqual(r["status"], "verified", r)
        self.assertEqual(r["loop_breaker"]["mutations"], 2)
        self.assertEqual(r["loop_breaker"]["fallbacks"], [])
        self.assertTrue(r["clean"])

    def test_settings_can_disable_or_bound_it(self):
        off = dict(CFG, loop_breaker=dict(enabled=False))
        r = self.play([call(1), call(2), call(3), edit(4), DONE], off, BASE)
        self.assertEqual((r["status"], r["loop_breaker"]["detected"]), ("verified", 0))

    def test_default_has_no_temperature_fallback(self):
        r = self.play([call(1), call(2), call(3), DONE], CFG, BASE)
        self.assertEqual((r["status"], r["generation_reason"]), ("stalled", "repetition"))
        self.assertEqual(r["requests"], 3)
        self.assertEqual(set(self.sampling()), {(0, 42)})
        self.assertEqual(
            r["loop_breaker"], dict(detected=2, mutations=1, fallbacks=[], stopped=True)
        )
        self.assertFalse(r["loop_breaker_used"])
        self.assertEqual(
            self.kinds(), ["loop_detected", "loop_mutation", "loop_detected", "loop_stop"]
        )

    def test_default_stop_still_reaches_the_early_check_and_stays_clean(self):
        self.runner.journal = self.root / "active"
        cfg = dict(CFG, feature="verify_on_stop", stage="test")
        r = self.play([edit(1), call(2), call(3), call(4)], cfg, BASE)
        self.assertEqual(
            (r["generation_status"], r["generation_reason"]), ("stalled", "repetition")
        )
        self.assertEqual((r["status"], r["clean"]), ("verified", True))

    def test_fallback_that_ends_in_a_final_answer_is_not_clean(self):
        r = self.play([edit(1), call(2), call(3), call(4), DONE], FALLBACK, BASE)
        self.assertEqual(r["status"], "verified", r)
        self.assertEqual(self.sampling()[-1], (0.4, 43))
        self.assertEqual((r["stop_class"], r["clean"]), ("final", False))


if __name__ == "__main__":
    unittest.main()
