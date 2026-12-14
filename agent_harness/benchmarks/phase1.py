"""Milestone 1 acceptance runner. No inference or generated commands."""

import json
import signal
import time
import uuid
from pathlib import Path

from ..common import Record, ensure
from ..image import build
from ..sandbox import LOG_LIMIT, REQUIRED, Runner, checked, require
from .fixtures import fixtures, roundtrip

PY = ["/usr/bin/python3", "-I", "-B", "-c"]
STRESS = """import errno, os, subprocess, time
from pathlib import Path
def cg(name):
    return Path('/sys/fs/cgroup', name).read_text()
def value(file, key):
    return int(dict(row.split() for row in cg(file).splitlines())[key])
initial=int(cg('memory.current'))
payload=bytearray(32*1024**2)
assert int(cg('memory.current')) > initial+16*1024**2
assert int(cg('memory.max')) <= 1024**3 and cg('memory.swap.max').strip()=='0'
count=value('cpu.stat','nr_throttled')
tasks=[subprocess.Popen(['/usr/bin/python3','-I','-c','import time;t=time.monotonic()+1.5\\nwhile time.monotonic()<t: pass']) for i in range(4)]
assert all(p.wait()==0 for p in tasks)
assert value('cpu.stat','nr_throttled')>count
kids=[]
try:
    for i in range(66):
        kids.append(subprocess.Popen(['/usr/bin/sleep','10']))
except OSError as e:
    assert e.errno==errno.EAGAIN and value('pids.events','max')>0
else:
    raise AssertionError('pids cap missing')
finally:
    for p in kids: p.terminate()
    for p in kids: p.wait()
try:
    with open('fill','wb',buffering=0) as f:
        for _ in range(66): f.write(b'x'*1024**2)
except OSError as e:
    assert e.errno==errno.ENOSPC
else:
    raise AssertionError('workspace limit missing')
finally:
    Path('fill').unlink(missing_ok=True)
print('limits OK')
"""


MEMORY_TEST = """from pathlib import Path
import subprocess
base=Path('/sys/fs/cgroup')
assert int((base/'memory.max').read_text())==128*1024**2
assert int((base/'memory.swap.max').read_text())==0
def kills():
    return int(dict(line.split() for line in (base/'memory.events').read_text().splitlines())['oom_kill'])
old=kills()
child=subprocess.run(['/usr/bin/python3','-I','-c','data=bytearray(160*1024**2)'],timeout=6)
assert child.returncode==-9 and kills()>old
print('memory OK')
"""


def controls():
    values = dict.fromkeys(REQUIRED, True)
    require(values)
    for key in REQUIRED:
        for broken in (values | {key: False}, {k: v for k, v in values.items() if k != key}):
            try:
                require(broken)
            except RuntimeError:
                continue
            raise RuntimeError("accepted missing control " + key)
    return sorted(REQUIRED)


def acceptance(runner, out, report):
    canary = (out / "host-only").resolve()
    canary.write_text("canary")
    runner.env["HARNESS_CANARY"] = "host-only"
    r, _ = runner.run(
        {},
        set(),
        PY
        + [
            "import os,sys; assert not os.path.exists(sys.argv[1]); "
            "assert 'HARNESS_CANARY' not in os.environ; print('isolated')",
            str(canary),
        ],
        canary=canary,
    )
    ensure(checked(r) == "isolated" and canary.read_text() == "canary", "canary")
    report["M1-01"] = "pass"
    # Isolate the enforcement test in a small cgroup and verify the ceiling before allocation.
    with runner.container(15, canary, memory_mb=128) as name:
        response = runner.pod("exec", name, *PY, MEMORY_TEST, timeout=10)
        ensure(checked(response) == "memory OK", "memory enforcement")
    report["memory_limit_test"] = "128 MiB cgroup killed the bounded 160 MiB child"
    r, _ = runner.run({}, set(), PY + [STRESS], timeout=25)
    ensure(checked(r) == "limits OK", "resource checks")
    r, _ = runner.run({}, set(), PY + ["import os;os.write(1,b'x'*1048576)"])
    ensure(r["code"] == 0 and r["omitted"] == 1048576 - LOG_LIMIT, "log quota")
    r, _ = runner.run(
        {},
        set(),
        PY + [
            "import os; os.write(1,b'OUT'+b'x'*1048570+b'END'); "
            "os.write(2,b'ERR'+b'y'*8192+b'END')"
        ],
    )
    ensure(r["code"] == 0 and r["omitted"] == 1048576 + 8198 - LOG_LIMIT, "mixed log quota")
    ensure(
        r["stdout"].startswith("OUT") and r["stderr"].startswith("ERR")
        and all(r[key].endswith("END") for key in ("stdout", "stderr")),
        "missing verification diagnostics",
    )
    for entry, target in (("build", "."), (".agent_notes.md", "/opt/inside.py")):
        r, tree = runner.run(
            {}, set(), PY + [f"import os; os.symlink({target!r}, {entry!r})"]
        )
        ensure(r["code"] == 0 and tree is None, "collector accepted linked output")
    r, _ = runner.run(
        {}, set(), ["/usr/bin/bash", "-c", "sleep 20 & echo started; wait"], timeout=2
    )
    ensure(
        r["timeout"]
        and "started" in r["stdout"]
        and r["seconds"] - 2 + runner.metrics[-1]["teardown_s"] <= 5,
        "timeout cleanup",
    )
    try:
        with runner.container(10, canary) as name:

            def interrupt(*args):
                raise KeyboardInterrupt

            old = signal.signal(signal.SIGALRM, interrupt)
            try:
                signal.alarm(1)
                runner.pod("exec", name, "/usr/bin/sleep", "15")
                raise RuntimeError("interrupt did not fire")
            finally:
                signal.alarm(0)
                signal.signal(signal.SIGALRM, old)
    except KeyboardInterrupt:
        if not runner.journal.exists() and runner.metrics[-1].get("teardown_s", 6) <= 5:
            report["interrupt_cleanup"] = True
        else:
            raise
    name = "ah-m1-" + uuid.uuid4().hex
    try:
        # Simulate a lost marker while retaining the state-scoped labels.
        checked(runner.pod(*runner.launch_args(name, 60)))
        ensure(runner.reap() <= 5, "restart cleanup")
        status = runner.pod("container", "exists", name)
        ensure(not status["timeout"] and status["code"] == 1, "orphan still present")
    finally:
        runner.remove(name)
    report["M1-02"] = "pass"
    report["container_patch"] = roundtrip(out, runner)
    report["M1-03"] = "pass"
    report["container_fixtures"] = fixtures(out, runner)
    report["M1-04"] = "pass"


def main():
    out = Path("evidence/M1") / str(time.time_ns())
    out.mkdir(mode=0o700, parents=True)
    print(out, flush=True)
    runner = Runner(Path(".m1-cache"))
    report: Record = {
        "schema_version": 1,
        "baseline_ctx": 32768,
        "slots": 1,
        "model_calls": 0,
        "status": "fail",
        "containers": runner.metrics,
        **{f"M1-0{i}": "pending" for i in range(1, 5)},
    }
    try:
        with runner.lock():
            report["negative_controls"] = controls()
            report["local_patch"] = roundtrip(out)
            report["M1-03"] = "local pass"
            report["local_fixtures"] = fixtures(out)
            report["M1-04"] = "local pass"
            archive = runner.state / "rootfs.tar"
            tmp = runner.state / "image.tmp"
            report["rootfs_sha256"] = build(tmp)
            tmp.replace(archive)
            print("Offline rootfs", report["rootfs_sha256"], flush=True)
            report["status"] = "blocked"
            report["image_id"] = runner.prepare(archive)
            report["status"] = "fail"
            acceptance(runner, out, report)
            ensure(not runner.journal.exists(), "unreaped container")
            report["status"] = "pass"
    except Exception as exc:
        report["error"] = str(exc)
        print(str(exc)[:1000], flush=True)
    finally:
        (out / "isolation.json").write_text(json.dumps(report, indent=2) + "\n")
        print(report["status"], out / "isolation.json")
    return {"pass": 0, "fail": 1, "blocked": 2}[report["status"]]
