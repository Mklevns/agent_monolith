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

    def test_gpu_ttl(self):
        with patch.object(server, "GPU_CACHE", None), patch.object(
            server.time, "monotonic", return_value=0
        ) as clock, patch.object(server.subprocess, "check_output", return_value="0, GPU") as query:
            self.assertEqual(server.gpu(), [["0", "GPU"]])
            clock.return_value = 2.9
            server.gpu()
            query.assert_called_once()
            clock.return_value = 3
            server.gpu()
            self.assertEqual(query.call_count, 2)

    def test_campaign_progress(self):
        root = self.path / "p7"
        root.mkdir()
        server.cfg["campaigns"] = {"Phase 7": dict(dir=str(root), total=32)}
        self.assertEqual(server.campaigns()[0]["found"], False)
        start = dict(order=1, pair="S1-1", arm="7B", shape="search", kind="start")
        server.save(root / "events.json", [start, dict(start, kind="finish"), dict(start, order=2, kind="start")])
        row = server.campaigns()[0]
        self.assertEqual((row["done"], row["total"], row["current"]["order"], row["paused"]), (1, 32, 2, False))
        (root / "PAUSE").touch()
        (root / "events.json").write_text("{broken")
        row = server.campaigns()[0]
        self.assertEqual((row["done"], row["current"], row["paused"]), (0, None, True))

    @patch.object(server, "gpu", return_value=[])
    def test_summary_cache(self, gpu):
        path = self.path / "run-1.json"
        result = self.path / "result.json"
        item = dict(id="1", started=1, repo="demo", path=str(self.path), task="First")
        server.save(path, item)
        server.save(result, dict(status="verified"))
        with patch.object(server, "read", wraps=server.read) as reader:
            self.assertEqual(server.summary()["runs"][0]["status"], "verified")
            reader.reset_mock()
            server.summary()
            self.assertFalse(any(c.args[0] in (path, result) for c in reader.call_args_list))
            server.save(result, dict(status="failed"))
            self.assertEqual(server.summary()["runs"][0]["status"], "failed")
            result.unlink()
            self.assertEqual(server.summary()["runs"][0]["status"], "unknown")
            server.save(path, dict(item, task="Second", status="verified"))
            self.assertEqual(server.summary()["runs"][0]["title"], "Second")
            path.unlink()
            self.assertEqual(server.summary()["runs"], [])
            self.assertNotIn(path, server.SUMMARY_CACHE)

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

    def test_launch_options(self):
        (self.path/"a").touch()
        server.cfg.update(root=str(self.path), endpoint="http://localhost:8080", timeout=150)
        server.cfg["repos"]["demo"]=str(self.path)
        payload=dict(repo="demo", task="edit", files=["a"], readonly=[], create=[],
                     check="true", share_check=True, max_requests=5, ctx=8192)
        with patch.object(server,"gpu",return_value=[]), patch.object(server, "active", None), patch.object(server,"git",side_effect=["a"*40,""]), patch.object(
            server.subprocess,"Popen"
        ) as proc, patch.object(server.threading,"Thread"):
            proc.return_value.stderr.readline.return_value="Evidence evidence/M3/42"
            server.start(payload)
            args=proc.call_args.args[0]
            for option in ("--endpoint=http://localhost:8080","--ctx=8192","--timeout=150","--max-requests=5","--share-check"):
                self.assertIn(option,args)
            self.assertFalse(any(a.startswith("--threads") for a in args))
            self.assertEqual(server.summary()["runtime"]["max_requests"],5)
        for bad in (dict(timeout=0), dict(max_requests=True),dict(ctx=4096,max_tokens=2048),dict(check="")):
            with self.assertRaises(ValueError):
                server.start(dict(payload,**bad))
        with patch.dict(server.cfg,endpoint="https://example.org"):
            with self.assertRaises(ValueError):
                server.runtime_options({})

    def test_copy_check_command(self):
        import shlex
        repo=str(self.path/"a b'c")
        server.cfg["repos"]["app"]=repo
        (self.path/"changes.patch").write_bytes(b"diff")
        server.save(self.path/"result.json",dict(status="verified",patch_sha256=server.hashlib.sha256(b"diff").hexdigest()))
        item=dict(id="1",repo="app",path=str(self.path),title="task",started=1)
        self.assertEqual(shlex.split(server.detail(item)["apply_command"]),
                         ["agent-harness","apply",str(self.path),"--repo",repo,"--check"])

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
                    server.cfg["repos"]["my repo"]=str(self.path)
                    url=origin+"/api/repos/my%20repo/files"
                    with patch.object(server,"git",side_effect=["a"*40,"z\0.env\0a\0target/b\0x.pem\0","a"*40,"b"*40,"b\0"]) as git:
                        for expected in (["a","z"],["a","z"],["b"]):
                            with opener.open(url) as res:
                                self.assertEqual(json.load(res)["files"],expected)
                        self.assertEqual(git.call_count,5)
                    with self.assertRaises(http.HTTPError) as missing:
                        opener.open(origin+"/api/repos/missing/files")
                    self.assertEqual(missing.exception.code,404)
                    missing.exception.close()
                    for req in (http.Request(url,headers={"Sec-Fetch-Site":"cross-site"}),http.Request(origin+"/api/state",headers={"Host":"elsewhere"}),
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
