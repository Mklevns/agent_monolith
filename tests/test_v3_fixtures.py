"""Requalify the frozen v3 fixtures locally: base fails as declared, reference passes."""

import importlib.util
import unittest
from pathlib import Path

from agent_harness.benchmarks.benchmark import V3, V3_SEALED, case, plan

spec = importlib.util.spec_from_file_location("v3gen", Path("benchmarks/v3/generate.py"))
gen = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gen)


class Fixtures(unittest.TestCase):
    def test_frozen_fixtures_grade_as_declared(self):
        for key in V3:
            with self.subTest(key=key):
                c = case(key)
                fixed = {**c["base"], **c["fix"]}
                self.assertEqual(
                    gen.run({**fixed, **c["hidden"]}, c["command"]), (0, c["expected"], "")
                )
                code, out, err = gen.run({**c["base"], **c["hidden"]}, c["command"])
                if c["fail"] == "wrong_output":
                    self.assertEqual((code, err), (0, ""))
                    self.assertNotEqual(out, c["expected"])
                else:
                    self.assertIn(c["fail"], err)
                self.assertEqual(gen.run(fixed, c["public"])[0], 0)
                self.assertTrue(set(c["base"]) - set(c["fix"]))
                self.assertFalse(set(c["hidden"]) & set(c["base"]))

    def test_snapshot_policy_and_plan(self):
        # Every path must pass the harness path policy and commit deterministically.
        first = plan(V3)
        self.assertEqual(first, plan(V3))
        self.assertEqual({k for k, v in first.items() if v["split"] == "sealed"}, set(V3_SEALED))

    def test_split(self):
        self.assertEqual(set(V3_SEALED), {"L2", "A2"})
        self.assertEqual(set(V3_SEALED), set(gen.SEALED))


if __name__ == "__main__":
    unittest.main()
