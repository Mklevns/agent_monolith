"""Offline toolchain qualification and M4-01."""

import json
import time
from pathlib import Path

from .. import runtime
from ..common import Record, digest, encoded, ensure, sha
from ..journal import store
from ..prompt import user
from ..sandbox import Runner, checked
from ..tools import Session
from . import benchmark_image, phase1, phase2, phase3
from .benchmark import case, controls, plan, tree
from .benchmark_image import IMAGE, ROOT

PARENT = "6f333566a472f5f584853c0b3b35d6681bdf2e513bdfdcfb958f92ff664bff77"
BASELINE = "0c6518dc3e02bfb97d33222ce2d15ff572531c8b8c554f24955af1d362b36159"
OLD = Path("benchmarks/v1/parent.json")


def load(p):
    return json.loads(p.read_text())


def resolve_model(model, parser):
    if model is None:
        try:
            model = Path(load(OLD)["model"])
        except FileNotFoundError:
            parser.error(f"--model is required when {OLD} is unavailable")
    try:
        return model.resolve(strict=True)
    except OSError as exc:
        parser.error(str(exc))


def identity():
    files = [
        "benchmark.py",
        "benchmark_image.py",
        "qualification.py",
        "sandbox.py",
        "inside.py",
        "tool_helper.py",
        "tools.py",
        "snapshot.py",
        "phase1.py",
        "phase2.py",
        "schema.py",
        "output.py",
        "verify.py",
        "fixtures.py",
    ]
    folder = Path(__file__).resolve().parent
    return sha(
        encoded(
            {p: digest(folder / p if (folder / p).exists() else folder.parent / p) for p in files}
        )
    )


def profile(runner, model, image_hash, exempt=()):
    """Compare the live strict profile with the parent baseline.

    exempt names host-built values (Phase 7: driver_sha256) that a later campaign pins in
    its own schedule instead of inheriting from the parent baseline."""
    old = load(OLD)
    ensure(
        sha(encoded(old)) == BASELINE and old["source_revision"] == PARENT,
        "parent baseline mismatch",
    )
    current = runtime.preflight(runner, model, benchmark_image=(IMAGE, image_hash))
    current["rootfs_sha256"] = image_hash
    for k, v in current.items():
        if k not in (
            "source_revision",
            "image_id",
            "model_identity",
            "rootfs_sha256",
            "flags",
            *exempt,
        ):
            ensure(old[k] == v, "profile drift: " + k)
    ensure(current["flags"][2:] == old["flags"][2:], "flag drift")
    return current


def log_probe(runner):
    files = tree(case("P4")["base"])
    s = Session(runner, files, set(files))
    try:
        row = json.loads(s.dispatch(phase2.choice(1, "bash", command="bash run.sh")))
        marker = "unicode casefold required"
        ensure(
            row["status"] == "nonzero_exit"
            and row["truncated"]
            and row["stdout_bytes"] > 4000
            and marker not in row["content"],
            "noise preview",
        )
        cursor: Record = {}
        for i in range(2, 80):
            part = json.loads(
                s.dispatch(phase2.choice(i, "read_file", path="log://" + row["log_id"], **cursor))
            )
            if marker in part["content"]:
                return dict(pages=i - 1, bytes=row["stdout_bytes"], diagnostic_recovered=True)
            if "next" not in part:
                break
            cursor = part["next"]
        raise ValueError("diagnostic not recovered")
    finally:
        s.close()


def qualify(root, model, exempt=()):
    start = identity()
    registry = plan()
    ensure(registry == plan(), "nondeterministic fixtures")
    for k, v in load(OLD)["commits"].items():
        ensure(
            registry[k]["commit"] == v and case(k)["task"] == phase3.TASKS[k], "M3 fixture drift"
        )
    store(root / "fixtures.json", registry)
    r = Runner(ROOT)
    with r.lock():
        image = benchmark_image.build()
        profile_data = profile(r, model, image, exempt)
        store(root / "profile.json", profile_data)
        versions = checked(
            r.run(
                {},
                set(),
                ["/usr/bin/bash", "-ec", "python3 -B -m pytest --version; cargo -V; rustc -V"],
            )[0]
        )
        print(versions, flush=True)
        checks = dict(versions=versions, negative=phase1.controls(), isolation={})
        phase1.acceptance(r, root, checks["isolation"])
        phase2.scripted(r, checks)
        checks["log"] = log_probe(r)
        r.benchmark_scope = True
        probe = Session(r, {}, set())
        try:
            rejection = json.loads(
                probe.dispatch(phase2.choice(1, "bash", command="printf x > unapproved"))
            )
            ensure(
                rejection.get("error_code") == "discarded_snapshot"
                and probe.tree == {}
                and not r.journal.exists(),
                "scope rejection or cleanup",
            )
            checks["scope"] = rejection
        finally:
            probe.close()
        with runtime.fresh_model(
            root, "preflight", model, time.monotonic() + 120, profile_data
        ) as driver:
            plain = driver("count", dict(messages=[user("")], max_tokens=1))["input_tokens"]
            ensure(734 - plain == 726, "schema cost changed")
            checks["fixed_tokens"] = 734 - plain
        print("Isolation, tools, GPU and paging passed", flush=True)
        controls(r, root)
        ensure(
            not r.journal.exists() and start == identity() and plan() == registry,
            "qualification drift",
        )
        checks["containers"] = r.metrics
        store(root / "preflight.json", checks)
        q = dict(
            status="pass",
            gate="M4-01",
            controls=40,
            implementation=start,
            image=image,
            hashes={
                f: digest(root / f)
                for f in ("preflight.json", "controls.json", "fixtures.json", "profile.json")
            },
        )
        store(root / "qualification.json", q)
        return q
