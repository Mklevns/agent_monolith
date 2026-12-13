import hashlib
import struct


def metadata(path):
    with path.open("rb") as f:
        def number(fmt):
            return struct.unpack("<"+fmt, f.read(struct.calcsize("<"+fmt)))[0]

        def string(keep=True):
            n = number("Q")
            if n > path.stat().st_size:
                raise ValueError("invalid string length")
            if keep:
                return f.read(n).decode("utf8", errors="replace")
            f.seek(n, 1)

        def value(t, keep=True):
            if t == 8:
                return string(keep)
            if t == 9:
                kind, n = number("I"), number("Q")
                if n > 10_000_000 or kind == 9:
                    raise ValueError("invalid array")
                if kind == 8:
                    for _ in range(n):
                        string(False)
                else:
                    f.seek(n*struct.calcsize("<"+formats[kind]), 1)
                return
            return number(formats[t])

        formats = "BbHhIif?xxQqd"
        if f.read(4) != b"GGUF" or number("I") != 3:
            raise ValueError("requires GGUF v3")
        info = {"tensors": number("Q")}
        for _ in range(number("Q")):
            key = string()
            v = value(number("I"))
            if key == "tokenizer.chat_template":
                info["template_sha256"] = hashlib.sha256(v.encode()).hexdigest()
            elif v is not None and len(str(v)) < 180:
                info[key] = v
        return info
