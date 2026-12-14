"""Arm B: programmatic tool execution and compact capability discovery.

The model sends one run_script call. The script runs in its own sandbox container
with no workspace and no network. Each tools.<name>(...) call inside it crosses a
line-framed stdio bridge to the host, where it is rebuilt as an ordinary tool-call
choice and sent through Session.dispatch under the base SPECS. Policy, path checks,
deadlines, log accounting and snapshot validation are therefore the same code path
as a direct call. Every bridged call is journaled before and after dispatch, so a
script that fails or times out midway still leaves a complete partial trace.
"""

import json
import os
import selectors
import signal
import subprocess
import time
from typing import Any

from .common import encoded, sha
from .output import CHARS, clip, fits, result, wire
from .schema import CODE_SPECS, SPECS, TOOLS, Reject, decode
from .tools import Session

MAX_CALLS = 40  # bridged calls per script
DEFAULT_TIMEOUT = 120  # seconds per script, including bridged calls
LINE_LIMIT = 1 << 20  # bytes per frame from the script
RESULT_LIMIT = 64 << 10  # bytes of result kept before clip() applies the model-facing cap
STDOUT_TAIL = 1000  # characters of captured print() output returned

# Runs inside the sandbox as `python3 -I -B -c CLIENT`. Frames use a private dup of
# fd 1; print() is captured. Anything the script writes is untrusted: the host
# validates every frame and dispatches it under the normal policy.
CLIENT = r"""
import io, json, os, sys, traceback
_out = os.fdopen(os.dup(1), "w", buffering=1)
_in = sys.stdin
_buf = io.StringIO()
sys.stdout = sys.stderr = _buf
def _send(obj):
    _out.write(json.dumps(obj, ensure_ascii=True) + "\n")
    _out.flush()
class _Tools:
    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        def call(**kwargs):
            _send({"op": "call", "tool": name, "args": kwargs})
            line = _in.readline()
            if not line:
                os._exit(3)
            return json.loads(line)
        return call
header = json.loads(_in.readline())
ns = {"tools": _Tools(), "__name__": "__script__"}
status, error = "ok", None
try:
    exec(compile(header["script"], "<script>", "exec"), ns)
except BaseException as exc:
    status = "error"
    error = "".join(traceback.format_exception_only(type(exc), exc))[-800:]
value = ns.get("result")
try:
    text = json.dumps(value, ensure_ascii=True, default=repr)
except (TypeError, ValueError):
    text = json.dumps(repr(value))
limit = header["result_limit"]
over = len(text) > limit
_send({"op": "done", "status": status, "error": error, "result_bytes": len(text),
       "result": text[:limit], "result_cut": over, "stdout": _buf.getvalue()[-header["stdout_tail"]:]})
"""


class BridgeAbort(Exception):
    """A bridged call left the session without a confirmed outcome."""


def converse(argv, env, timeout, header, handler, *, line_limit=LINE_LIMIT):
    """Run argv, send one header line, answer call frames, return the done frame.

    The process group is killed on expiry, protocol violation or handler failure.
    """
    start = time.monotonic()
    proc = subprocess.Popen(
        argv,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        start_new_session=True,
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    stdin = proc.stdin
    os.set_blocking(stdin.fileno(), False)
    out: dict[str, Any] = dict(done=None, timeout=False, protocol=None, frames=0, stderr="")
    pending, err = bytearray(), bytearray()
    write_buf = bytearray((json.dumps(header) + "\n").encode())
    stdin_registered = False
    try:
        with selectors.DefaultSelector() as sel:
            sel.register(proc.stdout, selectors.EVENT_READ, 0)
            sel.register(proc.stderr, selectors.EVENT_READ, 1)
            sel.register(proc.stdin, selectors.EVENT_WRITE, 2)
            stdin_registered = True

            def flush_pending():
                nonlocal stdin_registered
                while (
                    b"\n" in pending
                    and out["done"] is None
                    and out["protocol"] is None
                    and not out["timeout"]
                    and not write_buf
                ):
                    line, _, rest = bytes(pending).partition(b"\n")
                    pending[:] = rest
                    if len(line) > line_limit:
                        out["protocol"] = "oversized_frame"
                        return
                    out["frames"] += 1
                    try:
                        frame = decode(line.decode())
                    except (Reject, UnicodeError):
                        out["protocol"] = "invalid_frame"
                        return
                    if not isinstance(frame, dict) or frame.get("op") not in ("call", "done"):
                        out["protocol"] = "invalid_frame"
                        return
                    if frame["op"] == "done":
                        out["done"] = frame
                        return
                    reply = handler(frame)
                    if time.monotonic() - start >= timeout:
                        out["timeout"] = True
                        return
                    write_buf.extend((wire(reply) + "\n").encode())
                    if not stdin_registered:
                        sel.register(stdin, selectors.EVENT_WRITE, 2)
                        stdin_registered = True

            while (
                sel.get_map()
                and out["done"] is None
                and out["protocol"] is None
                and not out["timeout"]
            ):
                left = timeout - (time.monotonic() - start)
                if left <= 0:
                    out["timeout"] = True
                    break
                for key, _ in sel.select(left):
                    if key.data == 2:
                        try:
                            written = os.write(key.fd, write_buf[:4096])
                        except BlockingIOError:
                            continue
                        except BrokenPipeError:
                            out["protocol"] = out["protocol"] or "closed_pipe"
                            break
                        del write_buf[:written]
                        if not write_buf:
                            sel.unregister(proc.stdin)
                            stdin_registered = False
                            flush_pending()
                        continue
                    chunk = os.read(key.fd, 65536)
                    if not chunk:
                        sel.unregister(key.fileobj)
                        continue
                    if key.data == 1:
                        err.extend(chunk[: max(0, 4096 - len(err))])
                        continue
                    pending.extend(chunk)
                    flush_pending()
                    if len(pending) > line_limit and b"\n" not in pending:
                        out["protocol"] = "oversized_frame"
                    if out["done"] is not None or out["protocol"] is not None or out["timeout"]:
                        break
    except BrokenPipeError:
        out["protocol"] = out["protocol"] or "closed_pipe"
    finally:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        proc.wait()
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                stream.close()
            except BrokenPipeError:
                pass
    out.update(
        code=proc.returncode, seconds=time.monotonic() - start, stderr=err.decode(errors="replace")
    )
    return out


def search(query, counter):
    words = [w for w in query.lower().split() if w]
    hits = [
        t["function"]
        for t in TOOLS
        if any(
            w in t["function"]["name"] or w in t["function"]["description"].lower() for w in words
        )
    ]
    if not hits:
        return clip(result("ok", "No match. Tools: " + ", ".join(SPECS)), counter)
    return clip(result("ok", wire(hits)), counter)


class Bridge:
    def __init__(self, session, number):
        self.session = session
        self.number = number
        self.calls = 0
        self.limited = False
        self.trace = []
        self.start_tree = session._tree

    def event(self, kind, **fields):
        journal = getattr(self.session, "journal", None)
        if journal is not None:
            journal.event(kind, script=self.number, **fields)

    def blob(self, data):
        journal = getattr(self.session, "journal", None)
        return journal.blob(data) if journal is not None else sha(data)

    def checkpoint(self):
        journal = getattr(self.session, "journal", None)
        return journal.checkpoint(self.session._tree) if journal is not None else None

    def call_id(self, i):
        key = f"bridge.{self.number}.{i}"
        while key in self.session.seen:
            key += "_"
        return key

    def handle(self, frame):
        tool, args = frame.get("tool"), frame.get("args")
        if type(tool) is not str or not isinstance(args, dict):
            return result("error", "Call tools.<name>(field=value).", error_code="invalid_call")
        if self.calls >= MAX_CALLS:
            self.limited = True
            return result(
                "error", f"Script call limit ({MAX_CALLS}) reached.", error_code="call_limit"
            )
        key = self.call_id(self.calls)
        self.calls += 1
        raw = wire(
            dict(
                index=0,
                finish_reason="tool_calls",
                message=dict(
                    role="assistant",
                    content=None,
                    tool_calls=[
                        dict(
                            id=key,
                            type="function",
                            function=dict(name=tool, arguments=json.dumps(args)),
                        )
                    ],
                ),
            )
        )
        self.event(
            "bridge_intent",
            call_id=key,
            tool=tool[:64],
            arguments=self.blob(encoded(args)),
            tree=self.checkpoint(),
        )
        started = time.monotonic()
        row = decode(self.session.dispatch(raw, SPECS))
        self.event(
            "bridge_outcome",
            call_id=key,
            status=row["status"],
            error_code=row.get("error_code"),
            exit_code=row.get("exit_code"),
            result_sha256=sha(encoded(row)),
            tree=self.checkpoint(),
            tool_us=round((time.monotonic() - started) * 1e6),
        )
        self.trace.append(
            dict(tool=tool[:64], status=row["status"], error_code=row.get("error_code"))
        )
        if row["status"] == "runner_error":
            raise BridgeAbort(self.session.failure or "bridged call stopped the session")
        return row

    def finish(self, r):
        done = r["done"] or {}
        if r["timeout"]:
            status, code, text = "timeout", "script_timeout", "Script stopped at its time limit."
        elif r["protocol"]:
            status, code, text = (
                "error",
                "bridge_protocol",
                "Script broke the tool bridge protocol.",
            )
        elif not r["done"]:
            status, code, text = "error", "script_crashed", "Script exited without a result."
        elif done.get("status") != "ok":
            status, code, text = "error", "script_error", str(done.get("error"))[:800]
        else:
            status, code, text = "ok", None, str(done.get("result"))[:RESULT_LIMIT]
        stdout = str(done.get("stdout") or "")[-STDOUT_TAIL:]
        fields = dict(
            calls=self.calls,
            call_limit_hit=self.limited,
            workspace_changed=self.session._tree != self.start_tree,
        )
        if code:
            fields["error_code"] = code
        if stdout:
            fields["stdout"] = stdout
        row = result(status, text, **fields)
        row["truncated"] = bool(done.get("result_cut"))
        if "stdout" in row and not fits(dict(row, content="\n…\n"), self.session.counter):
            row.pop("stdout", None)
            row["truncated"] = True
        try:
            row = clip(row, self.session.counter)
        except RuntimeError:
            if "stdout" not in row:
                raise
            row.pop("stdout", None)
            row["truncated"] = True
            row = clip(row, self.session.counter)
        self.event(
            "script_end",
            status=status,
            error_code=code,
            calls=self.calls,
            call_limit_hit=self.limited,
            result_bytes=done.get("result_bytes"),
            returned_chars=len(wire(row)),
            truncated=row["truncated"],
            frames=r["frames"],
            seconds=round(r["seconds"], 3),
            tree=self.checkpoint(),
        )
        return row


class CodeSession(Session):
    """Exposes run_script and search_tools. Base tools are reachable only through the bridge."""

    specs = CODE_SPECS
    journal = None
    scripts = 0

    def execute(self, tool, args):
        if tool == "search_tools":
            return search(args["query"], self.counter), self._tree
        if tool in SPECS:
            # Only bridged calls get here: outer calls are parsed under CODE_SPECS.
            return super().execute(tool, args)
        timeout = min(600, args.get("timeout_s", DEFAULT_TIMEOUT))
        if self.deadline is not None:
            timeout = min(timeout, int(self.deadline - self.clock()))
        if timeout < 1:
            raise Reject("budget_exhausted", "No command time remains.")
        self.scripts += 1
        bridge = Bridge(self, self.scripts)
        bridge.event(
            "script_begin", script_sha256=bridge.blob(args["script"].encode()), timeout_s=timeout
        )
        header = dict(script=args["script"], result_limit=RESULT_LIMIT, stdout_tail=STDOUT_TAIL)
        with self.runner.container(timeout, "/host-secret", marker=False) as name:
            r = converse(
                [*self.runner.script_argv(name), CLIENT],
                self.runner.env,
                timeout,
                header,
                bridge.handle,
            )
        if self.closed:
            raise RuntimeError(self.failure or "session closed during script")
        return bridge.finish(r), self._tree


def qualify(runner, counter=len):
    """Scripted bridge checks against a real Runner. No model. Call inside runner.lock()."""
    from .benchmarks.phase2 import choice

    tree = {"a.py": [False, "x = 1\n"], "ro.py": [False, "y = 2\n"]}
    s = CodeSession(runner, tree, set(tree), editable={"a.py"}, counter=counter)
    checks = {}

    def script(i, text, **kw):
        return decode(s.dispatch(choice(i, "run_script", script=text, **kw)))

    row = script(
        1,
        "result = [tools.read_file(path='a.py')['status'], tools.read_file(path='../x')['error_code'],"
        " tools.edit_file(path='ro.py', old='y', new='z')['error_code'],"
        " tools.edit_file(path='a.py', old='x = 1', new='x = 2')['status'],"
        " tools.bash(command='cat a.py')['content']]",
    )
    checks["policy"] = (
        row["status"] == "ok"
        and json.loads(row["content"]) == ["ok", "unsafe_path", "protected_path", "ok", "x = 2\n"]
        and s.tree["a.py"][1] == "x = 2\n"
        and s.tree["ro.py"] == tree["ro.py"]
    )
    row = script(
        2,
        "import os, socket\nresult = [os.path.exists('/work/a.py'), os.path.exists('/host-secret')]\n"
        "try:\n    socket.create_connection(('1.1.1.1', 53), 2)\n    result.append('net')\n"
        "except OSError:\n    result.append('no_net')",
    )
    checks["isolation"] = row["status"] == "ok" and json.loads(row["content"]) == [
        False,
        False,
        "no_net",
    ]
    row = script(3, "tools.read_file(path='a.py')\nwhile True: pass", timeout_s=3)
    checks["timeout"] = row["status"] == "timeout" and row["calls"] == 1 and not s.closed
    row = script(4, "result = 'x' * 3_000_000")
    checks["cap"] = row["truncated"] and len(wire(row)) <= CHARS
    s.close()
    leaked = runner.pod(
        "ps", "-a", "--filter", "label=io.agent-harness.phase1=managed", "--format", "{{.Names}}"
    )
    checks["teardown"] = (
        not leaked["code"] and not leaked["stdout"].strip() and not runner.journal.exists()
    )
    return dict(status="pass" if all(checks.values()) else "fail", checks=checks)
