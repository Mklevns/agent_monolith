"""Offline console and Antigravity boundary checks."""
import json
import tempfile
import unittest
import urllib.request as http
from pathlib import Path
from threading import Thread
from unittest.mock import patch

import bridge
import server


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.path = Path(td.name)
        for module in (server, bridge):
            change = patch.object(module, "STATE", self.path)
            change.start()
            self.addCleanup(change.stop)
        cfg = patch.object(server, "cfg", {"repos": {}, "model": "example.gguf", "history": []}, create=True)
        cfg.start()
        self.addCleanup(cfg.stop)

    def test_mcp_draft_never_executes(self):
        msg = dict(method='tools/call',params=dict(name='monolith_draft',arguments=dict(task="Check formatting")))
        with patch.object(server.subprocess, "Popen") as dispatch:
            bridge.respond(msg)
            self.assertTrue(bridge.respond(msg)["isError"])
            dispatch.assert_not_called()
        self.assertEqual(server.read(self.path/'draft.json')['task'], 'Check formatting')

    def test_mcp_status_omits_code(self):
        server.save(self.path/'run-1.json', dict(status="verified",task="private source",path="hidden"))
        answer=bridge.respond(dict(method="tools/call",params=dict(name="monolith_status")))
        self.assertIn("verified", str(answer))
        self.assertNotIn("private source", str(answer))
        self.assertNotIn("hidden", str(answer))

    def test_files_and_repo(self):
        for name in [
            "/etc/passwd", "../src", "a/../b", ".git/config", ".env", "./foo", "a//b",
            "target/out.py", "secret.pem", "debug.log", ".gitattributes", ".agent_notes.md",
        ]:
            with self.assertRaises(ValueError):
                server.validate_files([name])
        with self.assertRaises(ValueError):
            server.start(dict(repo="/arbitrary"))
        with patch.dict(server.cfg["repos"], {"demo": str(self.path)}):
            with self.assertRaisesRegex(ValueError, "existing tracked input"):
                server.start(dict(repo="demo", task="create only", check="", files=[], readonly=[], create=["new.py"]))

    def test_empty_title_numeric_sort_and_missing_state_dir(self):
        self.assertEqual(server.title_for(""), "Untitled run")
        self.assertEqual(server.title_for("   \n  "), "Untitled run")
        nested = self.path / "fresh" / "state"
        with patch.object(server, "STATE", nested), patch.object(bridge, "STATE", nested):
            bridge.respond(dict(method="initialize", params=dict(clientInfo=dict(name="test"))))
            self.assertTrue((nested / "bridge.json").is_file())
            reply = bridge.respond(dict(method="tools/call", params=dict(name="monolith_draft", arguments=dict(task="Fix bug"))))
            self.assertNotIn("isError", reply)
            again = bridge.respond(dict(method="tools/call", params=dict(name="monolith_draft", arguments=dict(task="Second"))))
            self.assertTrue(again["isError"])
            server.save(nested / "run-9.json", dict(status="failed_checks", task="old", path="p9"))
            server.save(nested / "run-10.json", dict(status="verified", task="new", path="p10"))
            status = bridge.respond(dict(method="tools/call", params=dict(name="monolith_status")))
            self.assertIn("verified", status["content"][0]["text"])

    def test_patch_digest(self):
        f=self.path/'changes.patch'
        f.write_bytes(b'original')
        server.save(self.path/'result.json',dict(status="verified",patch_sha256=server.hashlib.sha256(f.read_bytes()).hexdigest()))
        item=dict(id="1",repo="app",path=str(self.path),title="task",started=1)
        self.assertEqual(server.detail(item)["patch"],"original")
        f.write_bytes(b'changed')
        self.assertEqual(server.detail(item)["status"],"integrity_error")
        self.assertFalse(server.detail(item)["patch"])

    def test_http_boundaries(self):
        with server.ThreadingHTTPServer(("127.0.0.1",0),server.Handler) as site:
            origin="http://127.0.0.1:"+str(site.server_port)
            with patch.object(server,"ORIGIN",origin),patch.object(server,"gpu",return_value=[]):
                opener=http.build_opener(http.ProxyHandler({}))
                thread=Thread(target=site.serve_forever,daemon=True)
                thread.start()
                try:
                    with opener.open(origin+"/api/state") as res:
                        token=json.load(res)["csrf"]
                    for req in (http.Request(origin+"/api/state",headers={"Host":"elsewhere"}),
                                http.Request(origin+"/api/start",data=b'{}'),
                                http.Request(origin+"/api/start",data=b'{}',headers={"Origin":"https://elsewhere","X-Monolith":token})):
                        with self.assertRaises(http.HTTPError) as err:
                            opener.open(req)
                        self.assertEqual(err.exception.code,403)
                        err.exception.close()
                finally:
                    site.shutdown()
                    thread.join()


if __name__ == '__main__':
    unittest.main()
