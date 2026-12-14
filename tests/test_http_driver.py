import json
import os
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from agent_harness.agent import Deadline
from agent_harness.http_driver import MAX_RESPONSE, HttpDriver, address


class HTTP(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.data = b'{"ok":true}'
        self.delay = 0
        self.status = 200
        self.extra = 0
        test = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                test.calls.append((self.command, self.path))
                test.started.set()
                time.sleep(test.delay)
                try:
                    self.send_response(test.status)
                    self.send_header("Content-Length", str(len(test.data) + test.extra))
                    self.end_headers()
                    self.wfile.write(test.data)
                except OSError:
                    pass

            def do_POST(self):
                json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self.do_GET()

            def log_message(self, *args):
                pass

        self.started = threading.Event()
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        self.url = f"http://localhost:{server.server_port}"
        self.driver = HttpDriver(self.url)

    def test_contract(self):
        with patch.dict(os.environ, HTTP_PROXY="http://127.0.0.1:1", NO_PROXY=""):
            for op in ("health", "props", "count", "chat", "tokenize"):
                self.assertTrue(self.driver(op, {})["ok"])
        self.assertEqual(
            self.calls,
            [
                ("GET", "/health"),
                ("GET", "/props"),
                ("POST", "/v1/chat/completions/input_tokens"),
                ("POST", "/v1/chat/completions"),
                ("POST", "/tokenize"),
            ],
        )
        self.assertEqual(address("http://[::1]:8080"), ("::1", 8080))
        for bad in (
            "https://localhost",
            "http://0.0.0.0",
            "http://user@localhost",
            "http://localhost?",
            "http://localhost/#x",
            "http://example.org",
            "http://localhost:0",
            "http://127.0.0.1/path",
        ):
            with self.assertRaises(ValueError):
                HttpDriver(bad)

    def test_invalid(self):
        self.data = b'{"a":1,"a":2}'
        with self.assertRaises(ValueError):
            self.driver("props", {})
        self.extra = 1
        with self.assertRaisesRegex(RuntimeError, "truncated"):
            self.driver("props", {})
        self.extra = MAX_RESPONSE
        with self.assertRaisesRegex(RuntimeError, "oversized"):
            self.driver("props", {})
        self.status = 302
        with self.assertRaisesRegex(RuntimeError, "302"):
            self.driver("props", {})

    def test_cancel(self):
        self.delay = 1

        def stop():
            self.started.wait(2)
            self.driver.cancel()

        t = threading.Thread(target=stop)
        t.start()
        with self.assertRaises(Deadline):
            self.driver("props", {})
        t.join(2)
        with self.assertRaises(Deadline):
            HttpDriver(self.url, deadline=time.monotonic() + 0.03)("props", {})
