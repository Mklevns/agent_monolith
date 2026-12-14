import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_harness.benchmarks.probes import CASES, dry_run, replay, request, result, scripted, user
from agent_harness.benchmarks.sweep import memory_stats, summarize, trial
from agent_harness.gguf import metadata


class Fake:
    def __init__(self):
        self.rows = []
        self.bodies = []

    def record(self, row):
        self.rows.append(row)

    def __call__(self, op, body):
        content = body["messages"][-1]["content"]
        n = content.count(" x") + 810
        if op == "count":
            return {"input_tokens": n}
        self.bodies.append(body)
        ids = [part.split()[0] for part in content.split(" ID ")[1:]]
        return dict(
            usage=dict(prompt_tokens=n),
            choices=[dict(finish_reason="stop", message=dict(content=" ".join(ids)))],
        )


class Tests(unittest.TestCase):
    def test_all_five(self):
        rows = dry_run()
        self.assertEqual(len(rows), 5)
        for i, row in enumerate(rows):
            self.assertEqual(row["reply"]["tool_call_id"], f"call_{i}")
            self.assertEqual(
                json.loads(row["call"]["tool_calls"][0]["function"]["arguments"]), CASES[i][1]
            )

    def test_duplicate_key_and_types(self):
        for raw in [
            '{"path":"x","path":"src/main.rs","start":1,"end":8}',
            '{"path":"src/main.rs","start":true,"end":8}',
            "{}",
        ]:
            m = scripted(0)
            m["tool_calls"][0]["function"]["arguments"] = raw
            with self.assertRaises(ValueError):
                result(m, 0)

    def test_extra_call(self):
        m = scripted(0)
        m["tool_calls"] *= 2
        with self.assertRaises(ValueError):
            result(m, 0)

    def test_no_id(self):
        m = scripted(0)
        del m["tool_calls"][0]["id"]
        with self.assertRaises(ValueError):
            result(m, 0)

    def test_protocol(self):
        b = request([user("x")])
        self.assertFalse(b["parallel_tool_calls"])
        self.assertEqual(len(b["tools"]), 4)

    def test_replay(self):
        a, b = Fake(), Fake()
        replay(a, False)
        replay(b, True)
        self.assertEqual(len(a.rows), 20)
        self.assertEqual(a.bodies[:10], b.bodies[:10])
        for x, y in zip(a.bodies[10:], b.bodies[10:]):
            self.assertNotEqual(x["messages"][1], y["messages"][1])
            self.assertEqual(x["messages"][2:], y["messages"][2:])
        self.assertIsNone(summarize([dict(run="same", **r) for r in a.rows])["same"]["cached"])

    def test_sizing(self):
        for ctx in (16384, 32768, 65536):
            f = Fake()
            self.assertTrue(trial(f, ctx, 0))
            self.assertEqual(f.rows[0]["actual"] + 2048 + 512, ctx)

    def test_missing_device(self):
        with self.assertRaises(ValueError):
            memory_stats([{"cards": {"0": {}}}])

    def test_memory_peaks(self):
        samples = [
            dict(cards={i: dict(used=n, free=16000 - n) for i in "01"}) for n in (200, 15000, 800)
        ]
        self.assertEqual(memory_stats(samples)["1"]["min_free"], 1000)

    def test_count_mismatch(self):
        self.assertFalse(summarize([dict(run="protocol", actual=10, preflight=9)])["counts_match"])

    def test_gguf_rejects_short_file(self):
        with TemporaryDirectory() as td:
            p = Path(td) / "invalid"
            p.write_bytes(b"oops")
            with self.assertRaises(ValueError):
                metadata(p)
