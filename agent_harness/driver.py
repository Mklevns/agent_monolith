import json
import os
import selectors
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

from .schema import decode
from .snapshot import MAX_BYTES


class Driver:
    def __init__(self, proc, out, name, *, deadline=None):
        self.proc, self.out, self.name = proc, out, name
        self.rows = []
        self.flags: list[str] = []
        self.cancelled = False
        self.pending = bytearray()
        self.deadline = deadline
        self.timeout = 1200
        for pipe in (proc.stdin, proc.stdout):
            os.set_blocking(pipe.fileno(), False)

    def cancel(self):
        self.cancelled = True
        self.proc.terminate()

    def __call__(self, op, body):
        end = time.monotonic() + self.timeout
        if self.deadline is not None:
            end = min(end, self.deadline)
        data = memoryview((json.dumps(dict(op=op, body=body)) + "\n").encode())
        with selectors.DefaultSelector() as sel:

            def ready():
                left = end - time.monotonic()
                if left <= 0 or not sel.select(left):
                    self.cancel()
                    if end == self.deadline:
                        from .agent import Deadline

                        raise Deadline()
                    raise TimeoutError(op)

            sel.register(self.proc.stdin, selectors.EVENT_WRITE)
            while data:
                ready()
                try:
                    data = data[os.write(self.proc.stdin.fileno(), data) :]
                except BlockingIOError:
                    continue
                except BrokenPipeError:
                    raise RuntimeError("driver stopped, see " + self.name + ".log") from None
            sel.unregister(self.proc.stdin)
            sel.register(self.proc.stdout, selectors.EVENT_READ)
            start = 0
            while (nl := self.pending.find(b"\n", start)) < 0:
                if len(self.pending) > MAX_BYTES * 8 * 4:
                    raise RuntimeError("oversized driver response")
                ready()
                try:
                    block = os.read(self.proc.stdout.fileno(), 65536)
                except BlockingIOError:
                    continue
                if not block:
                    raise RuntimeError("driver stopped, see " + self.name + ".log")
                start = len(self.pending)
                self.pending.extend(block)
            line = self.pending[:nl].decode()
            del self.pending[: nl + 1]
        obj = decode(line)
        if "error" in obj:
            raise RuntimeError(obj["error"])
        return obj

    def record(self, row):
        self.rows.append(row)
        with (self.out / "replay.jsonl").open("a") as f:
            print(json.dumps(dict(run=self.name, **row)), file=f)


def flags_for(model, ctx, gpu, *, routes=Path("routes"), split=2, threads=8):
    args = [
        str(routes.resolve()),
        "-m",
        str(model),
        "-c",
        str(ctx),
        "-np",
        "1",
        "-ngl",
        "99" if gpu else "0",
        "--no-warmup",
        "--fit",
        "off",
        "--jinja",
        "--no-context-shift",
        "-t",
        str(threads),
    ]
    if gpu and split > 1:
        args += ["--split-mode", "layer", "--tensor-split", ",".join(["1"] * split)]
    return args


def terminate(proc):
    proc.terminate()
    try:
        proc.wait(timeout=0.2)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


@contextmanager
def launch(
    out,
    name,
    model,
    ctx,
    gpu,
    *,
    routes=Path("routes"),
    split=2,
    devices=None,
    deadline=None,
    threads=8,
):
    args = flags_for(model, ctx, gpu, routes=routes, split=split, threads=threads)
    env = None if devices is None else dict(os.environ, CUDA_VISIBLE_DEVICES=devices)
    with (out / (name + ".log")).open("w") as log:
        proc = subprocess.Popen(
            args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0, stderr=log, env=env
        )
        assert proc.stdout is not None and proc.stdin is not None
        driver = None
        failed = True
        try:
            driver = Driver(proc, out, name, deadline=deadline)
            driver.flags = args[1:]
            if deadline is not None:
                driver.timeout = max(driver.timeout, deadline - time.monotonic())
            yield driver
            failed = False
        finally:
            try:
                proc.stdin.close()
                grace = 15 if deadline is None else min(15, deadline - time.monotonic())
                if failed or driver is None or driver.cancelled or grace <= 0:
                    terminate(proc)
                else:
                    try:
                        proc.wait(timeout=grace)
                    except subprocess.TimeoutExpired:
                        terminate(proc)
                    except BaseException:
                        terminate(proc)
                        raise
            finally:
                proc.stdout.close()
        if proc.returncode and not driver.cancelled:
            if deadline is not None and time.monotonic() >= deadline:
                from .agent import Deadline

                raise Deadline()
            raise RuntimeError(f"driver exit {proc.returncode}")
