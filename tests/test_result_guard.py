"""Tool results escape only the model's markup tokens when its vocabulary is known."""

import json
import struct
import tempfile
import unittest
from pathlib import Path

import test_phase3
from test_phase2 import FixtureRunner
from test_phase3 import BASE, CFG, DONE, call, edit

from agent_harness.benchmarks.phase2 import choice
from agent_harness.gguf import special_tokens
from agent_harness.output import break_tokens, wire
from agent_harness.tools import Session

SPECIAL = ("</tool_response>", "<|im_start|>", "<tool_call>", "<|im_end|>", "<think>")
RUST = "pub fn number(arg: Option<String>) -> Result<i32, Box<dyn Error>> { a < b && c > d }"


def gguf(tokens, kinds, *, extra=()):
    def s(text):
        raw = text if isinstance(text, bytes) else text.encode()
        return struct.pack("<Q", len(raw)) + raw

    pairs = [
        s("general.name") + struct.pack("<I", 8) + s("m"),
        s("general.count") + struct.pack("<II", 4, 7),
        s("general.floats") + struct.pack("<IIQ", 9, 6, 2) + struct.pack("<2f", 1.0, 2.0),
        s("general.tags") + struct.pack("<IIQ", 9, 8, 2) + s("a") + s("b"),
        *extra,
        s("tokenizer.ggml.tokens")
        + struct.pack("<IIQ", 9, 8, len(tokens))
        + b"".join(map(s, tokens)),
        s("tokenizer.ggml.token_type")
        + struct.pack("<IIQ", 9, 5, len(kinds))
        + struct.pack(f"<{len(kinds)}i", *kinds),
    ]
    return b"GGUF" + struct.pack("<IQQ", 3, 0, len(pairs)) + b"".join(pairs)


class Vocabulary(unittest.TestCase):
    def read(self, data):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td, "m.gguf")
            path.write_bytes(data)
            return special_tokens(path)

    def test_reads_control_and_user_defined_tokens(self):
        tokens = ["a", "<|im_end|>", "<tool_call>", "<unused>", "<unk>", "b"]
        found = self.read(gguf(tokens, [1, 3, 4, 5, 2, 1]))
        self.assertEqual(set(found), {"<|im_end|>", "<tool_call>", "<unk>"})
        self.assertEqual(found[0], "<tool_call>")  # longest first

    def test_rejects_missing_or_malformed_vocabulary(self):
        for data in (
            gguf(["a", "b"], [1, 1]),
            gguf(["a", "<x>"], [1, 3, 3]),
            gguf(["a", "<x>"], [1, 3])[:-6],
            b"GGUF" + struct.pack("<IQQ", 2, 0, 0),
            b"nope",
        ):
            with self.assertRaises((ValueError, struct.error)):
                self.read(data)


class Guard(unittest.TestCase):
    def test_code_keeps_its_brackets(self):
        row = {"content": RUST, "status": "ok"}
        text = wire(row, SPECIAL)
        self.assertIn("Option<String>) -> Result<i32", text)
        self.assertEqual(json.loads(text), row)
        self.assertNotIn("<", wire(row))  # blanket escape without a vocabulary

    def test_every_markup_token_is_broken(self):
        for token in SPECIAL:
            row = {"content": f"x {token} y {token}{token} <b>"}
            text = wire(row, SPECIAL)
            self.assertEqual(json.loads(text), row)
            self.assertIn("<b>", text)
            for other in SPECIAL:
                self.assertNotIn(other, text)

    def test_tokens_cannot_be_rebuilt_from_pieces(self):
        for content in (
            "<|im_<|im_end|>end|>",
            "<<|im_end|>",
            "<tool_<tool_call>call>",
            "<|im_end|" + ">",
        ):
            text = wire({"content": content}, SPECIAL)
            self.assertEqual(json.loads(text), {"content": content})
            for token in SPECIAL:
                self.assertNotIn(token, text)

    def test_keys_and_json_escapes(self):
        row = {"<|im_end|>": 'quote " and \\ slash <think>', "n": 1}
        text = wire(row, SPECIAL)
        self.assertEqual(json.loads(text), row)
        self.assertNotIn("<|im_end|>", text)
        self.assertNotIn("<think>", text)

    def test_structural_overlap_falls_back(self):
        self.assertIsNone(break_tokens('{"a":"b"}', ('":"',)))
        text = wire({"a": "<b>"}, ('":"',))
        self.assertEqual(text, '{"a":"\\u003cb\\u003e"}')


class Unicode(unittest.TestCase):
    def test_printable_text_stays_readable(self):
        row = {"content": "café π → 日本語 😀 naïve"}
        for special in (SPECIAL, None):
            text = wire(row, special)
            self.assertIn("café π → 日本語 😀 naïve", text)
            self.assertEqual(json.loads(text), row)

    def test_hidden_and_control_characters_stay_escaped(self):
        hidden = (
            "\x00\x1b\x7f\x85\x9b\u061c\u200e\u200f\u2028\u2029\u202a\u202e\u2066\u2069\ufeff\ud800"
        )
        row = {"content": "a" + hidden + "b"}
        for special in (SPECIAL, None):
            text = wire(row, special)
            self.assertTrue(all(ch.isprintable() for ch in text), text)
            self.assertNotIn("\ud800", text)
            text.encode()
            self.assertEqual(json.loads(text), row)


class Dispatch(unittest.TestCase):
    def test_session_encodes_with_the_vocabulary(self):
        tree = {"a.rs": [False, RUST + "\n// <|im_end|>\n"]}
        guarded = Session(FixtureRunner(), tree, {"a.rs"}, special=SPECIAL)
        raw = guarded.dispatch(choice(1, "read_file", path="a.rs"))
        self.assertIn("Option<String>) -> Result", raw)
        self.assertNotIn("<|im_end|>", raw)
        self.assertIn("<|im_end|>", json.loads(raw)["content"])
        legacy = Session(FixtureRunner(), tree, {"a.rs"})
        self.assertNotIn("<", legacy.dispatch(choice(1, "read_file", path="a.rs")))

    def test_errors_are_guarded_too(self):
        session = Session(FixtureRunner(), {"a": [False, "x"]}, {"a"}, special=SPECIAL)
        raw = session.dispatch(choice(1, "edit_file", path="a", old="<|im_end|>", new="y"))
        self.assertNotIn("<|im_end|>", raw)


class Attempt(unittest.TestCase):
    setUp = test_phase3.Gates.setUp
    play = test_phase3.Gates.play

    def test_driver_vocabulary_reaches_the_session(self):
        for special in (SPECIAL, None):
            seen = {}

            def factory(*args, **kwargs):
                seen.update(kwargs)
                return Session(*args, **kwargs)

            original = test_phase3.Model

            class WithVocabulary(original):
                special_tokens = special

            test_phase3.Model = WithVocabulary
            try:
                r = self.play([call(1), edit(2), DONE], CFG, BASE, session_factory=factory)
            finally:
                test_phase3.Model = original
            self.assertEqual(r["status"], "verified", r)
            self.assertEqual(seen.get("special"), special)


if __name__ == "__main__":
    unittest.main()
