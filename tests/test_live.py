import unittest
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent_harness.benchmarks import live
from agent_harness.benchmarks.probes import fake_server


class Check(unittest.TestCase):
    def test_complete(self):
        def mock(path, body=None):
            if path == "/health":
                return {"status": "ok"}
            if path == "/props":
                return dict(
                    model_path="model.gguf",
                    total_slots=1,
                    chat_template="test",
                    default_generation_settings={"n_ctx": 16384},
                )
            if path.endswith("input_tokens"):
                return {"input_tokens": 700}
            msg = (
                fake_server(body)
                if body["max_tokens"] == 192
                else dict(role="assistant", content="OK")
            )
            return dict(
                usage=dict(prompt_tokens=700), choices=[dict(message=msg, finish_reason="stop")]
            )

        with (
            TemporaryDirectory() as td,
            patch.object(live, "call", mock),
            patch.object(live, "monitor", return_value=nullcontext([])),
            patch("builtins.print"),
        ):
            self.assertEqual(live.check(Path(td), Path("model.gguf")), 0)
            self.assertEqual(len((Path(td) / "replay.jsonl").read_text().splitlines()), 12)

    def test_reject_overflow(self):
        with patch.object(live, "call", return_value={"input_tokens": 1000}):
            with self.assertRaises(ValueError):
                live.Live(Path("."), 1024)("count", {"max_tokens": 1})

    def test_reject_unchecked(self):
        with self.assertRaises(ValueError):
            live.Live(Path("."), 8192)("chat", {})
