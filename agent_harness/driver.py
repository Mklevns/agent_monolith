import json
import subprocess
import selectors
from contextlib import contextmanager
from pathlib import Path
from .schema import decode


class Driver:
    def __init__(self, proc, out, name):
        self.proc, self.out, self.name = proc, out, name
        self.rows = []

    def __call__(self, op, body):
        self.proc.stdin.write(json.dumps(dict(op=op, body=body))+"\n")
        self.proc.stdin.flush()
        with selectors.DefaultSelector() as sel:
            sel.register(self.proc.stdout, selectors.EVENT_READ)
            if not sel.select(timeout=1200):
                raise TimeoutError(op)
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("driver stopped, see "+self.name+".log")
        obj = decode(line)
        if "error" in obj:
            raise RuntimeError(obj["error"])
        return obj

    def record(self, row):
        self.rows.append(row)
        with (self.out/"replay.jsonl").open("a") as f:
            print(json.dumps(dict(run=self.name, **row)), file=f)


def flags_for(model, ctx, gpu):
    args = [str(Path("routes").resolve()), "-m", str(model), "-c", str(ctx), "-np", "1",
            "-ngl", "99" if gpu else "0", "--no-warmup", "--fit", "off", "--jinja",
            "--no-context-shift", "-t", "8"]
    if gpu:
        args += ["--split-mode", "layer", "--tensor-split", "1,1"]
    return args


@contextmanager
def launch(out, name, model, ctx, gpu):
    args = flags_for(model, ctx, gpu)
    with (out/(name+".log")).open("w") as log:
        proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                text=True, stderr=log)
        try:
            driver = Driver(proc, out, name)
            driver.flags = args[1:]
            yield driver
        finally:
            proc.stdin.close()
            try:
                proc.wait(15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            proc.stdout.close()
        if proc.returncode:
            raise RuntimeError(f"driver exit {proc.returncode}")
