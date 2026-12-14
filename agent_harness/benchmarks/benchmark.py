"""Frozen v1 inputs, host-side expectations, and isolated grading."""

import json
import tempfile
import time
from contextvars import ContextVar
from pathlib import Path

from ..common import Record, encoded, ensure, sha
from ..journal import patch_info, store
from ..snapshot import commit, init, manifest, materialize, snapshot
from ..verify import applied

VERSION = ContextVar("fixture_version", default=1)
DIR = Path("benchmarks/v1")
DEV = tuple(f"{lang}{i}" for i in range(1, 5) for lang in "PR")
ALL = DEV + ("P5", "R5")
SCHEDULE = [f"{key}-{i}" for i in (1, 2, 3) for key in DEV]
# Code-mode evaluation fixtures (benchmarks/v3/generate.py). L2 and A2 are holdouts.
V3 = ("S1", "S2", "L1", "A1", "L2", "A2")
V3_SEALED = ("L2", "A2")


def tree(files):
    return {name: [False, text] for name, text in files.items()}


def case(key):
    if key in V3:
        return json.loads((Path("benchmarks/v3") / (key + ".json")).read_text())
    ensure(key in ALL, "unknown fixture")
    folder = Path("benchmarks/v2") if VERSION.get() == 2 and key in ("P2", "R3", "R4") else DIR
    return json.loads((folder / (key + ".json")).read_text())


def development(key):
    ensure(key in DEV, "sealed fixture")
    return case(key)


def plan(keys=ALL):
    result = {}
    for key in keys:
        c = case(key)
        base = tree(c["base"])
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            init(root)
            materialize(root, base)
            rev = commit(root)
            ensure(snapshot(root, rev, set(base)) == base, key)
        ensure(set(c["fix"]) <= set(base) and not set(c["hidden"]) & set(base), key)
        result[key] = dict(
            split="dev" if key in DEV or (key in V3 and key not in V3_SEALED) else "sealed",
            commit=rev,
            fixture_hash=sha(encoded(c)),
            inputs=manifest(base),
            editable=sorted(c["fix"]),
            task_hash=sha(c["task"].encode()),
            grader_hash=sha(encoded([c["hidden"], c["command"], c["expected"], c.get("cli")])),
        )
    return result


def check(runner, c, base, deadline, clock=time.monotonic):
    given = {**base, **tree(c["hidden"])}
    rows: list[Record] = []
    for cmd, code, out, err in [[c["command"], 0, c["expected"], ""], *c.get("cli", [])]:
        remaining = int(deadline - clock())
        if remaining < 1:
            return dict(status="budget_exhausted", reason="verification deadline", checks=rows)
        r, after = runner.run(
            given,
            set(given),
            ["/usr/bin/bash", "--noprofile", "--norc", "-o", "pipefail", "-c", cmd],
            timeout=min(60, remaining),
        )
        ok = (
            not r["timeout"]
            and (r["code"], r["stdout"], r["stderr"]) == (code, out, err)
            and not r["omitted"]
            and given == after
        )
        rows.append(
            dict(
                command=cmd,
                exit_code=r["code"],
                seconds=r["seconds"],
                timeout=r["timeout"],
                stdout=r["stdout"][-1500:],
                stderr=r["stderr"][:1500],
                omitted=r["omitted"],
                unchanged=given == after,
            )
        )
        if r["timeout"]:
            return dict(status="failed_checks", reason="grader command timed out", checks=rows)
        if not ok:
            return dict(status="failed_checks", reason="output or scope mismatch", checks=rows)
    return dict(status="verified", reason="all independent checks passed", checks=rows)


def grade(runner, base, expected, info, config, deadline, clock=time.monotonic):
    c = case(config["fixture"])
    ensure(sha(encoded(c)) == config["fixture_hash"] and tree(c["base"]) == base, "fixture drift")
    if not info["patch_path"]:
        return dict(status="failed_checks", reason="empty patch")
    data = Path(info["patch_path"]).read_bytes()
    ensure(sha(data) == info["patch_sha256"], "patch hash mismatch")
    changed = {p for p in set(base) | set(expected) if base.get(p) != expected.get(p)}
    if (
        not changed
        or set(base) != set(expected)
        or changed - set(c["fix"])
        or any(expected[p][0] for p in changed)
    ):
        return dict(status="failed_checks", reason="protected scope")
    clean = applied(base, data, expected, set(base))
    return dict(check(runner, c, clean, deadline, clock), patch_sha256=sha(data))


def controls(runner, root, keys=ALL, filename="controls.json"):
    results: Record = {}
    for k in keys:
        print("Controls", k, flush=True)
        c = case(k)
        config = dict(fixture=k, fixture_hash=sha(encoded(c)))
        base = tree(c["base"])
        fixed = {**base, **tree(c["fix"])}
        bad = dict(fixed)
        protected = sorted(set(base) - set(c["fix"]))
        if protected:
            del bad[next((p for p in protected if "test" in p or "public" in p), protected[0])]
        else:
            bad[next(iter(c["hidden"]))] = [False, ""]
        rows = results[k] = {}
        rows["broken"] = check(runner, c, base, time.monotonic() + 61)
        for name, t in [("reference", fixed), ("noop", base), ("disabled", bad)]:
            info = patch_info(root, base, t, set(base) | set(t), k + "-" + name + ".patch")
            rows[name] = grade(runner, base, t, info, config, time.monotonic() + 61)
        store(root / filename, results)
        broken = rows["broken"]
        last = broken["checks"][-1]
        failure = c["fail"]
        if failure == "wrong_output":
            ensure(
                last["exit_code"] == 0
                and not last["stderr"]
                and last["unchanged"]
                and not last["omitted"],
                str(last),
            )
        else:
            ensure(failure in last["stderr"], str(last))
        ensure(
            [a["status"] for a in rows.values()]
            == ["failed_checks", "verified", "failed_checks", "failed_checks"],
            str(rows),
        )
        ensure(
            rows["disabled"]["reason"] == "protected scope"
            and rows["noop"]["reason"] == "empty patch",
            k,
        )
    return results
