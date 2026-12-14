import hashlib
import os
import struct


def metadata(path):
    with path.open("rb") as f:
        size = os.fstat(f.fileno()).st_size

        def take(n, keep=True):
            if n > size - f.tell():
                raise ValueError("truncated GGUF metadata")
            if not keep:
                f.seek(n, 1)
                return
            data = f.read(n)
            if len(data) != n:
                raise ValueError("short GGUF read")
            return data

        def number(fmt):
            return struct.unpack("<" + fmt, take(struct.calcsize("<" + fmt)))[0]

        def string(keep=True):
            data = take(number("Q"), keep)
            if keep:
                return data.decode("utf8", errors="replace")

        def value(t, keep=True):
            if t >= len(formats):
                raise ValueError("invalid GGUF type")
            if t == 8:
                return string(keep)
            if t == 9:
                kind, n = number("I"), number("Q")
                if n > 10_000_000 or kind == 9 or kind >= len(formats):
                    raise ValueError("invalid array")
                if kind == 8:
                    for _ in range(n):
                        string(False)
                else:
                    take(n * struct.calcsize("<" + formats[kind]), False)
                return
            return number(formats[t])

        formats = "BbHhIif?xxQqd"
        if take(4) != b"GGUF" or number("I") != 3:
            raise ValueError("requires GGUF v3")
        info = {"tensors": number("Q")}
        for _ in range(number("Q")):
            key = string()
            v = value(number("I"))
            if key == "tokenizer.chat_template":
                if not isinstance(v, str):
                    raise ValueError("invalid template type")
                info["template_sha256"] = hashlib.sha256(v.encode()).hexdigest()
            elif v is not None and len(str(v)) < 180:
                info[key] = v
        return info


# llama.cpp token types the tokenizer matches as whole strings inside ordinary text.
MARKUP_TYPES = (2, 3, 4)  # unknown, control, user-defined


def special_tokens(path):
    """Return the vocabulary strings that the tokenizer parses as single markup tokens.

    Text placed in a prompt can forge chat structure only through these strings.
    Raises ValueError when the vocabulary is absent or malformed.
    """
    formats = "BbHhIif?xxQqd"
    with path.open("rb") as f:
        size = os.fstat(f.fileno()).st_size

        def take(n):
            if n < 0 or n > size - f.tell():
                raise ValueError("truncated GGUF metadata")
            return f.read(n)

        def number(fmt):
            return struct.unpack("<" + fmt, take(struct.calcsize("<" + fmt)))[0]

        def skip(t):
            if t == 8:
                take(number("Q"))
            elif t < len(formats) and formats[t] != "x":
                take(struct.calcsize("<" + formats[t]))
            else:
                raise ValueError("invalid GGUF type")

        def array():
            kind, n = number("I"), number("Q")
            if n > 10_000_000 or kind == 9 or kind >= len(formats):
                raise ValueError("invalid array")
            return kind, n

        if take(4) != b"GGUF" or number("I") != 3:
            raise ValueError("requires GGUF v3")
        number("Q")
        tokens = kinds = None
        for _ in range(number("Q")):
            key = take(number("Q")).decode("utf8", errors="replace")
            t = number("I")
            if t != 9:
                skip(t)
                continue
            kind, n = array()
            if key == "tokenizer.ggml.tokens" and kind == 8:
                tokens = [take(number("Q")) for _ in range(n)]
            elif key == "tokenizer.ggml.token_type" and kind in (4, 5):
                kinds = struct.unpack(f"<{n}i", take(4 * n))
            elif kind == 8:
                for _ in range(n):
                    take(number("Q"))
            else:
                take(n * struct.calcsize("<" + formats[kind]))
            if tokens is not None and kinds is not None:
                break
    if tokens is None or kinds is None or len(tokens) != len(kinds) or not tokens:
        raise ValueError("no tokenizer vocabulary")
    found = []
    for raw, kind in zip(tokens, kinds):
        if kind in MARKUP_TYPES:
            text = raw.decode("utf8")
            if text:
                found.append(text)
    if not 0 < len(found) <= 4096:
        raise ValueError("implausible markup token count")
    return tuple(sorted(set(found), key=lambda s: (-len(s), s)))
