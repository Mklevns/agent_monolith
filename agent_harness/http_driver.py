"""Direct synchronous calls to a trusted, already loaded loopback llama-server."""

import http.client
import json
import re
import socket
import time
from contextlib import suppress

from .agent import Deadline
from .schema import decode

MAX_RESPONSE = 4 * 1024 * 1024
PATHS = {
    "health": "/health",
    "props": "/props",
    "count": "/v1/chat/completions/input_tokens",
    "chat": "/v1/chat/completions",
    "tokenize": "/tokenize",
}


def address(url):
    match = re.fullmatch(r"http://(127\.0\.0\.1|localhost|\[::1\])(?::([0-9]{1,5}))?/?", url)
    if not match or not 1 <= int(match[2] or 80) <= 65535:
        raise ValueError("expected loopback HTTP origin without path or credentials")
    return ("::1" if match[1] == "[::1]" else "127.0.0.1", int(match[2] or 80))


class HttpDriver:
    def __init__(self, endpoint, *, deadline=None):
        self.host, self.port = address(endpoint)
        self.deadline = deadline
        # Markup tokens of the served model, when its file is readable here.
        self.special_tokens: tuple[str, ...] | None = None
        self.cancelled = False
        self.active: socket.socket | None = None

    def cancel(self):
        self.cancelled = True
        sock = self.active
        if sock is not None:
            with suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
            sock.close()

    def remaining(self):
        left = 1200 if self.deadline is None else self.deadline - time.monotonic()
        if left <= 0 or self.cancelled:
            raise Deadline()
        return left

    def __call__(self, op, body):
        path = PATHS[op]
        conn = http.client.HTTPConnection(self.host, self.port, timeout=self.remaining())
        try:
            conn.connect()
            sock = conn.sock
            assert sock is not None
            self.active = sock
            sock.settimeout(self.remaining())
            if op in ("props", "health"):
                conn.request("GET", path)
            else:
                conn.request(
                    "POST",
                    path,
                    json.dumps(body, allow_nan=False).encode(),
                    {"Content-Type": "application/json"},
                )
            sock.settimeout(self.remaining())
            with conn.getresponse() as response:
                if response.status != 200:
                    raise RuntimeError(f"{op} returned HTTP {response.status}")
                size = response.length
                if size is not None and size > MAX_RESPONSE:
                    raise RuntimeError("oversized HTTP response")
                raw = response.read(MAX_RESPONSE + 1)
                if len(raw) > MAX_RESPONSE:
                    raise RuntimeError("oversized HTTP response")
                if size is not None and len(raw) != size:
                    raise RuntimeError("truncated HTTP response")
                obj = decode(raw.decode())
                self.remaining()
                if not isinstance(obj, dict) or "error" in obj:
                    raise RuntimeError(f"invalid {op} response")
                return obj
        except TimeoutError:
            if self.deadline is not None:
                raise Deadline() from None
            raise
        except (OSError, http.client.HTTPException):
            self.remaining()
            raise
        finally:
            self.active = None
            conn.close()
