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
