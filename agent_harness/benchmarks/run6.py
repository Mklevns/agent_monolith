"""Serial M6-01. Run from a clean Git checkout on the qualified host."""

import argparse
import json
import os
import shutil
import signal
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter
from contextlib import closing
from pathlib import Path

from .. import runtime
from ..common import digest, encoded, ensure, sha
from ..journal import recover, store, sync_dir
from ..sandbox import Runner
from ..snapshot import manifest as tree_manifest
from . import benchmark as bench
from . import benchmark_image, metrics, phase3, phase4
from . import preflight6 as pre
from . import qualification as q
from .sweep import memory_stats, monitor

pause = False
RETIRED = (
    "retired 2026-12-14: this schedule pins the pre-requalification image. Its results are "
    "historical. Use `agent-harness eval run` for new runs. `audit` still reads old evidence."
)
# Pinned by the campaign schedule instead of the parent baseline (routes.cpp has changed).
EXEMPT = ("driver_sha256",)


def request_pause(*_):
    global pause
    pause = True


def private_temp():
    path = Path.cwd() / ".m1-cache" / "tmp6"
    path.mkdir(mode=0o700, exist_ok=True)
    ensure(
        path.resolve() == path
        and path.stat().st_uid == os.getuid()
        and path.stat().st_mode & 0o777 == 0o700,
        "private temporary directory required",
    )
    tempfile.tempdir = os.environ["TMPDIR"] = str(path)
    ensure(shutil.disk_usage(path).free > 2**31, "insufficient space")
    with tempfile.TemporaryDirectory() as temp:
        subprocess.run(["git", "init", "-q", temp], check=True)
    ensure(not Path(temp).exists(), "temporary checkout cleanup")


def environment():
    keys = (
        "PATH",
        "LD_LIBRARY_PATH",
        "CUDA_VISIBLE_DEVICES",
        "TMPDIR",
        "LANG",
        "LC_ALL",
        "PYTHONPATH",
    )
    return dict(
        env={k: os.getenv(k) for k in keys},
        python=sys.version,
        executables={
            x: digest(Path(x).resolve())
            for x in (sys.executable, "/usr/bin/git", "/usr/bin/podman", "/usr/bin/nvidia-smi")
        },
        libraries=libraries(),
    )


def libraries():
    libs = {}
    for line in subprocess.check_output(["ldd", "./routes"], text=True).splitlines():
        ensure("not found" not in line, "missing library")
        for item in line.split():
            if item.startswith("/"):
                libs[item] = digest(Path(item))
    return libs


def manifest(root, spec, profile, frozen):
    registry = q.load(root / "fixtures.json")
    stable = {
        k: v
        for k, v in profile.items()
        if k not in ("image_id", "model_identity", "flags", "source_revision")
    }
    stable.update(
        flags=profile["flags"][2:], fixtures=sha(encoded(registry)), grader=frozen["implementation"]
    )
    ensure(encoded(stable) == encoded(spec["reference_settings"]), "reference mismatch")
    env = environment()
    return dict(
        provenance=pre.provenance(),
        settings=stable,
        arms=spec["arms"],
        runtime_sha256=runtime.source_hash(),
        executable_sha256=digest(Path("routes")),
        qualification_sha256=sha(encoded(frozen)),
        environment_sha256=sha(encoded(env)),
        environment=env,
        profile=profile,
        campaign=root.name,
        gates=digest(root / "tests.log"),
    )


def observe_host_pins(runner, model):
    """Build the benchmark image and check the strict profile. Call inside runner.lock()."""
    implementation = q.identity()
    image = benchmark_image.build()
    q.profile(runner, model, image, EXEMPT)
    return dict(rootfs_sha256=image, driver_sha256=digest(Path("routes")), grader=implementation)


def record_host_pins(root, spec, pins):
    ensure(q.identity() == pins["grader"], "source changed during requalification")
    if spec["host_pins"] == "pinned":
        ensure(
            all(spec["reference_settings"][k] == v for k, v in pins.items()), "host pin mismatch"
        )
    store(root / "host_pins.json", dict(host_pins=pins, source_revision=runtime.source_hash()))


def requalify(root, spec, model):
    """No model calls. Report (or, when pinned, check) the host-built schedule pins."""
    runner = Runner(q.ROOT)
    runner.benchmark_scope = True
    with runner.lock():
        pins = observe_host_pins(runner, model)
    record_host_pins(root, spec, pins)


def freeze(root, spec, model):
    pre.require_pinned(spec)
    before = pre.provenance()
    root.mkdir(mode=0o700)
    phase3.gates(root)
    print("Regression gates passed", flush=True)
    frozen = q.qualify(root, model, EXEMPT)
    ensure(frozen == phase4.validate(root), "qualification")
    m = manifest(root, spec, q.load(root / "profile.json"), frozen)
    ensure(m["provenance"] == before, "revision changed during qualification")
    p = root / "launch.json"
    store(p, m)
    p.chmod(0o400)
    pre.check_manifest(p)
    store(root / "events.json", [])
    print("Frozen", before["commit"], digest(p), flush=True)


def verify_live(root, m, model, pin):
    p = root / "launch.json"
    pre.check_manifest(p)
    ensure(digest(p) == pin and m == q.load(p), "launch changed")
    ensure(
        m["campaign"] == root.name
        and m["runtime_sha256"] == runtime.source_hash()
        and m["executable_sha256"] == digest(Path("routes")) == m["settings"]["driver_sha256"]
        and m["environment_sha256"] == sha(encoded(environment()))
        and m["gates"] == digest(root / "tests.log"),
        "runtime drift",
    )
    frozen = q.load(root / "qualification.json")
    ensure(
        sha(encoded(frozen)) == m["qualification_sha256"]
        and frozen["implementation"] == q.identity()
        and frozen["status"] == "pass"
        and frozen["controls"] == 40,
        "invalid qualification",
    )
    for name, h in frozen["hashes"].items():
        ensure(digest(root / name) == h, "qualification artifact drift")
    ensure(
        m["profile"] == q.load(root / "profile.json")
        and runtime.file_identity(model) == m["profile"]["model_identity"]
        and digest(q.IMAGE) == frozen["image"] == m["settings"]["rootfs_sha256"],
        "runtime assets",
    )


def config_for(root, m, row):
    tag, arm = row["pair"], row["arm"]
    key = tag[:2]
    c = bench.case(key)
    fixture = q.load(root / "fixtures.json")[key]
    ensure(sha(encoded(c)) == fixture["fixture_hash"], "fixture drift")
    base = bench.tree(c["base"])
    config = dict(
        m["profile"],
        stage=arm,
        feature=m["arms"][arm]["feature"],
        benchmark=m["provenance"]["config_sha256"][arm],
        fixture=key,
        fixture_hash=fixture["fixture_hash"],
        commit=fixture["commit"],
        allowed=sorted(base),
        editable=sorted(c["fix"]),
    )
    return base, c["task"], config


def trial(root, runner, model, m, row):
    tag = row["pair"]
    out = root / row["arm"]
    out.mkdir(mode=0o700, exist_ok=True)
    path = out / tag
    ensure(not path.exists(), "prior evidence")
    base, task, config = config_for(root, m, row)
    start = time.monotonic_ns()
    with monitor(out):
        result = runtime.one(out, tag, runner, model, base, task, config, verifier=bench.grade)
    end = time.monotonic_ns()
    (out / "gpu.json").replace(path / "gpu.json")
    (out / (tag + ".log")).replace(path / "driver.log")
    ensure(
        not runner.journal.exists()
        and result["teardown_complete"]
        and result["status"] not in ("interrupted", "unknown_execution_state"),
        "incomplete attempt",
    )
    store(path / "timing.json", dict(start=start, end=end))
    summary = audit_one(root, m, row)
    for file in path.rglob("*"):
        if file.is_file():
            with file.open("rb") as stream:
                os.fsync(stream.fileno())
    sync_dir(path)
    sync_dir(out)
    return summary


def audit_one(root, m, row):
    path = root / row["arm"] / row["pair"]
    r = q.load(path / "result.json")
    t = q.load(path / "timing.json")
    us = (t["end"] - t["start"]) // 1000
    ensure(us > 0 and r["teardown_complete"], "time or cleanup")
    status = "infrastructure" if r["status"] in metrics.BLOCKERS else "failed"
    trace = metrics.events(path)
    if status != "infrastructure":
        base, task, config = config_for(root, m, row)
        config.update(initial=tree_manifest(base), require_teardown=True)
        cfg = q.load(path / "manifest.json")
        ensure(
            cfg["config"] == config
            and cfg["task"] == task
            and r["config_hash"] == sha(encoded(config)),
            "config",
        )
        saved = recover(path, write_patch=False)
        ensure(
            saved["status"] == r["status"]
            and trace[-1]["kind"] == "terminal"
            and saved["requests"] == r["requests"] <= 30
            and saved["patch_sha256"] == r["patch_sha256"]
            and not saved["unconfirmed_checkpoints"],
            "journal",
        )
        gpu = memory_stats(q.load(path / "gpu.json"))
        ensure(min(v["min_free"] for v in gpu.values()) >= 1024, "headroom")
        for event in trace:
            ensure(
                event["kind"] not in ("note", "public_check", "finish_hint", "rebuild"), "flag leak"
            )
            if event["kind"] == "early_check":
                ensure(
                    row["arm"] == "5B"
                    and event["remaining_s"] >= 5
                    and not any(
                        x["kind"] in ("intent", "request") for x in trace[event["seq"] + 1 :]
                    ),
                    "stop",
                )
        if r["status"] == "verified":
            v = saved["verification"]
            ensure(
                v["status"] == "verified"
                and v["patch_sha256"] == digest(path / "changes.patch") == r["patch_sha256"]
                and r["elapsed_s"] < 1200
                and v["checks"]
                and all(
                    x["unchanged"] and not x["timeout"] and not x["omitted"] for x in v["checks"]
                ),
                "verification",
            )
            status = "verified"
    hashes = {str(f.relative_to(path)): digest(f) for f in path.rglob("*") if f.is_file()}
    return dict(
        status=status,
        outcome=r["status"],
        elapsed_us=us,
        evidence=sha(encoded(hashes)),
        rejections=dict(Counter(e["code"] for e in trace if e["kind"] == "rejected")),
    )


def decide(finished):
    ensure(
        [{k: r[k] for k in ("arm", "order", "pair", "holdout")} for r in finished]
        == pre.design()["trials"],
        "incomplete schedule",
    )
    totals = {}
    for arm in pre.ARMS:
        subset = [r for r in finished if r["arm"] == arm]
        wins = [r for r in subset if r["status"] == "verified"]
        times = [r["elapsed_us"] for r in subset]
        totals[arm] = dict(
            verified=len(wins),
            holdout=sum(r["holdout"] for r in wins),
            development=sum(not r["holdout"] for r in wins),
            tasks={k: sum(r["pair"][:2] == k for r in wins) for k in bench.ALL},
            median_us=statistics.median(times),
            solves_hour=metrics.solves_per_hour(len(wins), times),
            infrastructure=sum(r["status"] == "infrastructure" for r in subset),
        )
    a, b = totals.values()
    veto = (
        None in (a["solves_hour"], b["solves_hour"])
        or a["infrastructure"]
        or b["infrastructure"]
        or b["holdout"] < a["holdout"]
        or any(b["tasks"][k] + 2 <= a["tasks"][k] for k in bench.ALL)
    )
    gain = b["verified"] > a["verified"] or (
        b["verified"] == a["verified"] and b["median_us"] <= 0.9 * a["median_us"]
    )
    return dict(
        arms=totals,
        eligible_pending_safety_review=bool(
            not veto and gain and b["solves_hour"] >= a["solves_hour"]
        ),
    )


def index(root, spec, events, pin, m):
    with closing(sqlite3.connect(":memory:")) as db:
        state = pre.rebuild(db, spec["trials"], events, pin)
        db.commit()
        with closing(sqlite3.connect(root / "index.sqlite")) as dst:
            db.backup(dst)
        ensure(state != "invalid", "interrupted trial invalidates suite")
        for event in events[1::2]:
            summary = audit_one(root, m, event)
            ensure(all(event[k] == v for k, v in summary.items()), "evidence drift")
        if state == "complete":
            pairs = pre.pairs(db)
            report = decide(events[1::2])
            report.update(
                holdout_ok=pre.holdout_ok(pairs),
                pairs=pairs,
                gains=sum(a != "verified" and b == "verified" for _, _, a, b in pairs),
                losses=sum(a == "verified" and b != "verified" for _, _, a, b in pairs),
            )
            store(root / "report.json", report)
        return state


def run(root, spec, model, pin):
    m = q.load(root / "launch.json")
    verify_live(root, m, model, pin)
    events = q.load(root / "events.json")
    if index(root, spec, events, pin, m) == "complete":
        return
    phase4.validate(root)
    runner = Runner(q.ROOT)
    runner.benchmark_scope = True
    with runner.lock():
        ensure(not runner.journal.exists(), "pending cleanup")
        profile = q.profile(runner, model, m["settings"]["rootfs_sha256"], EXEMPT)
        ensure(
            all(v == m["profile"][k] for k, v in profile.items() if k != "image_id"), "live profile"
        )
        for row in spec["trials"][len(events) // 2 :]:
            private_temp()
            verify_live(root, m, model, pin)
            if pause or (root / "PAUSE").exists():
                break
            print(row["order"], row["arm"], row["pair"], flush=True)
            events.append(dict(row, manifest=pin, kind="start"))
            store(root / "events.json", events)
            result = trial(root, runner, model, m, row)
            events.append(dict(row, manifest=pin, kind="finish", **result))
            store(root / "events.json", events)
            print(result["outcome"], flush=True)
    print(index(root, spec, events, pin, m), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["requalify", "freeze", "run", "audit"])
    parser.add_argument("root", type=Path)
    parser.add_argument("--pin")
    args = parser.parse_args()
    if args.action != "audit":
        parser.error("Phase 6 " + RETIRED)
    root = args.root.resolve()
    ensure(not root.is_relative_to(Path.cwd()), "external evidence required")
    os.umask(0o077)
    bench.VERSION.set(2)
    spec = pre.design()
    model = (Path.cwd().parent / spec["reference_settings"]["model"]).resolve()
    private_temp()
    import fcntl

    with (root.parent / ".m6.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action == "requalify":
            root.mkdir(mode=0o700, exist_ok=True)
            requalify(root, spec, model)
            print(json.dumps(q.load(root / "host_pins.json"), indent=2))
        elif args.action == "freeze":
            freeze(root, spec, model)
        else:
            pre.require_pinned(spec)
            ensure(args.pin == digest(root / "launch.json"), "supply the frozen manifest hash")
            if args.action == "run":
                signal.signal(signal.SIGINT, request_pause)
                signal.signal(signal.SIGTERM, request_pause)
                run(root, spec, model, args.pin)
            else:
                print(
                    index(
                        root,
                        spec,
                        q.load(root / "events.json"),
                        args.pin,
                        q.load(root / "launch.json"),
                    )
                )


if __name__ == "__main__":
    main()
