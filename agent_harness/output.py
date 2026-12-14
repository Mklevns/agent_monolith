"""Canonical result serialization, run-scoped logs and bounded output."""

import json
import re
import secrets
import struct
from contextlib import contextmanager

from .schema import Reject

CHARS, TOKENS = 4000, 1200
# Used for one result while the context has room for several more of that size.
LARGE_CHARS, LARGE_TOKENS = 16000, 4000
CALL_BYTES, RUN_BYTES = 2 << 20, 16 << 20


HIDDEN = re.compile("[\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ufeff\ud800-\udfff]")


def wire(obj, special=None):
    """Serialize a value that will be placed in the prompt.

    Tool output must not be able to forge chat markup such as an end-of-turn token.
    Without a vocabulary every angle bracket is escaped. With the model's markup
    tokens (gguf.special_tokens) only those strings are broken, so code keeps its
    <, > and -> as written.
    """
    # Printable Unicode stays readable. JSON already escapes C0 controls. HIDDEN adds
    # the characters that could hide or reorder text: DEL, C1, bidi controls, line and
    # paragraph separators, the byte-order mark and lone surrogates.
    text = json.dumps(
        obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"), sort_keys=True
    )
    text = HIDDEN.sub(lambda m: f"\\u{ord(m[0]):04x}", text)
    if special:
        guarded = break_tokens(text, special)
        if guarded is not None:
            return guarded
    return text.replace("<", "\\u003c").replace(">", "\\u003e")


def break_tokens(text, special):
    """Escape the first character of every markup token. None if that cannot be done safely."""
    for _ in range(4):
        hit = False
        for token in special:
            if token in text:
                hit = True
                text = text.replace(token, f"\\u{ord(token[0]):04x}" + token[1:])
        if not hit:
            return text
        try:
            json.loads(text)
        except ValueError:
            # A token overlapped JSON structure. Fall back to the blanket escape.
            return None
    return None


def token_counter(driver):
    def count(text):
        body = {"content": text, "parse_special": False, "add_special": False}
        return len(driver("tokenize", body)["tokens"])

    return count


class Budget:
    """A token counter that also carries the size limit for the next result."""

    def __init__(self, count, chars=CHARS, tokens=TOKENS):
        self.count, self.chars, self.tokens = count, chars, tokens

    def __call__(self, text):
        return self.count(text)

    def allow(self, large):
        self.chars, self.tokens = (LARGE_CHARS, LARGE_TOKENS) if large else (CHARS, TOKENS)


def limits(counter):
    """(characters, tokens) allowed for one result. Plain counters get the standard limit."""
    return (counter.chars, counter.tokens) if isinstance(counter, Budget) else (CHARS, TOKENS)


def result(status="ok", content="", **kw):
    return {
        "status": status,
        "workspace_changed": False,
        "content": content,
        "truncated": False,
        **kw,
    }


def fits(row, counter):
    chars, tokens = limits(counter)
    text = wire(row)
    if len(text) > chars:
        return False
    try:
        n = counter(text)
        if type(n) is int and n > 0:
            return n <= tokens
    except Exception:
        pass
    # The pinned byte-level tokenizer cannot emit more tokens than ASCII bytes.
    return len(text) <= tokens


def shrink(build, limit, counter):
    # Try the complete payload first (no truncation metadata).
    hi = min(limit, limits(counter)[0])
    row = build(hi)
    if fits(row, counter):
        return row
    lo, best = -1, None
    while hi - lo > 1:
        mid = (lo + hi) // 2
        row = build(mid)
        if fits(row, counter):
            lo, best = mid, row
        else:
            hi = mid
    if best is None:
        raise RuntimeError("result metadata exceeds budget")
    return best


def clip(row, counter):
    if fits(row, counter):
        return row
    text = row["content"]

    def make(n):
        lo, hi = (n + 1) // 2, n // 2
        return dict(row, content=text[:lo] + "\n…\n" + (text[-hi:] if hi else ""), truncated=True)

    return shrink(make, len(text), counter)


def page(text, args, counter, *, log_complete=None):
    start, end = args.get("start", 1), args.get("end")
    offset = args.get("offset", 0)
    log = log_complete is not None
    base = result()
    if log:
        base["log_complete"] = log_complete
    pos = 0
    for _ in range(start - 1):
        pos = text.find("\n", pos) + 1
        if not pos:
            return base
    if pos == len(text) and not offset:
        return base
    if offset:
        nl = text.find("\n", pos)
        if offset > (len(text) if nl == -1 else nl) - pos:
            raise Reject("invalid_range", "Offset exceeds line length.")
        pos += offset
    # A page never needs to inspect more than the limit plus one code point after its start.
    stop = min(len(text), pos + limits(counter)[0] + 1)
    if end is not None:
        q = pos
        for _ in range(end - start + 1):
            nl = text.find("\n", q, stop)
            if nl < 0:
                break
            q = nl + 1
        else:
            stop = q

    def make(n):
        raw = text[pos : min(pos + n, stop)]
        pieces = raw.split("\n")
        if log:
            body = raw
        else:
            body = "\n".join(
                f"{start + i} | {s}" if i < len(pieces) - 1 or s else ""
                for i, s in enumerate(pieces)
            )
        row = dict(base, content=body)
        if pos + len(raw) < stop:
            line = start + len(pieces) - 1
            row.update(
                truncated=True,
                next={"start": line, "offset": len(pieces[-1]) + (offset if line == start else 0)},
            )
            if end is not None:
                row["next"]["end"] = end
        return row

    return shrink(make, stop - pos, counter)


class Logs:
    """Private per-session RAM. Raw bytes are never written to telemetry."""

    def __init__(self, per_call=CALL_BYTES, per_run=RUN_BYTES):
        self.per_call = per_call
        self.remaining = per_run
        self.entries = {}

    @contextmanager
    def transaction(self):
        """Only charge logs for a result the session accepts under its lock."""
        count, remaining = len(self.entries), self.remaining
        try:
            yield
        except BaseException:
            while len(self.entries) > count:
                self.entries.popitem()
            self.remaining = remaining
            raise

    def save(self, data, complete):
        if not data or len(self.entries) >= 256 or len(data) > self.remaining:
            return None
        key = secrets.token_hex(16)
        self.entries[key] = (bytes(data), complete)
        self.remaining -= len(data)
        return key

    def read(self, args, counter):
        entry = self.entries.get(args["path"][6:])
        if entry is None:
            raise Reject("log_unavailable", "Use a retained log from this run.")
        return page(entry[0].decode(errors="replace"), args, counter, log_complete=entry[1])


class Capture:
    """Decode bounded frames incrementally. Separate streams cannot forge a child exit."""

    def __init__(self, logs, *, expect_start=False, tail_limit=2048, chars=CHARS):
        self.started = not expect_start
        self.chars = chars
        self.logs = logs
        self.left = min(logs.remaining, logs.per_call)
        self.tail_limit = tail_limit
        # A late stream may reclaim space for its own prefix and suffix.
        self.stream_reserve = min(self.left // 2, 2 * tail_limit)
        self.buffer = bytearray()
        self.exit = None
        self.streams = [bytearray(), bytearray()]
        self.stream_tails = [bytearray(), bytearray()]
        self.totals = [0, 0]
        self.head, self.tail = bytearray(), bytearray()

    def feed(self, chunk):
        self.buffer.extend(chunk)
        while len(self.buffer) >= 5:
            kind, size = struct.unpack_from(">BI", self.buffer)
            if not self.started:
                if (kind, size) != (4, 7):
                    raise RuntimeError("missing child start frame")
                if len(self.buffer) < 12:
                    return
                if self.buffer[5:12] != b"started":
                    raise RuntimeError("invalid child start frame")
                del self.buffer[:12]
                self.started = True
                continue
            if (
                self.exit is not None
                or kind not in (1, 2, 3)
                or not 0 < size <= 32768
                or (kind == 3 and size != 4)
            ):
                raise RuntimeError("invalid shell frame")
            if len(self.buffer) < 5 + size:
                return
            data = self.buffer[5 : 5 + size]
            del self.buffer[: 5 + size]
            if kind == 3:
                self.exit = struct.unpack(">i", data)[0]
                continue
            self.totals[kind - 1] += size
            keep = min(size, self.left)
            stream = self.streams[kind - 1]
            self.left -= keep
            if keep < size and len(stream) + keep < self.stream_reserve:
                # The shared quota is full. Since the reserve is at most half
                # the quota, the other stream can always spare these bytes.
                borrow = min(size - keep, self.stream_reserve - len(stream) - keep)
                del self.streams[2 - kind][-borrow:]
                keep += borrow
            stream.extend(data[:keep])
            if self.tail_limit > 0:
                stream_tail = self.stream_tails[kind - 1]
                stream_tail.extend(data[-self.tail_limit :])
                del stream_tail[: -self.tail_limit]
            self.head.extend(data[: self.chars - len(self.head)])
            self.tail.extend(data)
            del self.tail[: -self.chars]

    def finish(self, timed_out, seconds, timeout, changed, counter):
        if not timed_out and (self.exit is None or self.buffer):
            raise RuntimeError("missing shell exit frame")
        total = sum(self.totals)
        saved = 0
        refs = {}
        for i, data in enumerate(self.streams):
            key = self.logs.save(data, not timed_out and len(data) == self.totals[i])
            if key:
                saved += len(data)
                refs["stderr_log_id" if i else "log_id"] = key
        if not refs.get("log_id") and "stderr_log_id" in refs:
            refs["log_id"] = refs["stderr_log_id"]
        status = "timeout" if timed_out else ("nonzero_exit" if self.exit else "ok")
        base = result(
            status,
            exit_code=None if timed_out else self.exit,
            elapsed_s=round(seconds, 4),
            timeout=timed_out,
            effective_timeout_s=timeout,
            workspace_changed=changed,
            log_complete=(saved == total and not timed_out),
            lost_bytes=total - saved,
            stdout_bytes=self.totals[0],
            stderr_bytes=self.totals[1],
            **refs,
        )

        def make(n):
            if n >= total:
                return dict(base, content=self.head.decode(errors="replace"), omitted_bytes=0)
            hi = n // 2
            text = self.head[: n - hi].decode(errors="replace") + "\n…\n"
            if hi:
                text += self.tail[-hi:].decode(errors="replace")
            return dict(base, content=text, truncated=True, omitted_bytes=total - n)

        return shrink(make, total, counter)
