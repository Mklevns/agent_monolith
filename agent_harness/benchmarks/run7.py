"""Serial Phase 7 code-mode sentinel. Run from a clean Git checkout on the qualified host.

Reuses the Phase 6 runner (freeze, live verification, trial, audit) with the
Phase 7 schedule, arm B's code_mode flag, the v3 fixtures and the decision
rules locked in PHASE7.md.

  python3 -B run7.py requalify ROOT       bridge + v3 grader controls only, no model calls
  python3 -B run7.py freeze ROOT
  python3 -B run7.py run ROOT --pin HASH
  python3 -B run7.py audit ROOT --pin HASH
"""

import argparse
import json
import os
import signal
import sqlite3
import statistics
from contextlib import closing
from pathlib import Path

from .. import codemode, runtime
from ..common import digest, encoded, ensure, sha
from ..journal import store
from ..sandbox import Runner
from . import benchmark as bench
from . import benchmark_image, metrics, phase3, phase4, run6
from . import preflight7 as pre
from . import qualification as q

_audit6 = run6.audit_one
_verify6 = run6.verify_live
ERRORS = {
    "budget_exhausted",
    "infrastructure_error",
    "stalled",
    "context_limit",
    "unknown_execution_state",
}
BRIDGE = {"bridge_protocol", "call_limit", "script_timeout"}
# Pinned by the Phase 7 schedule instead of the parent baseline (routes.cpp has changed).
EXEMPT = ("driver_sha256",)


def requalify(root, spec, model):
    """No model calls. Build the benchmark image, check the strict profile, run the script
    container under real Podman/SELinux and the v3 grader controls, and report the host pins.

    With a pending schedule this is the step that produces host_pins.json. With a pinned
    schedule the observed values must match the pins."""
    runner = Runner(q.ROOT)
    runner.benchmark_scope = True
    keys = tuple(k for k in pre.SHAPES if k in bench.V3)
    implementation = q.identity()
    with runner.lock():
        image = benchmark_image.build()
        q.profile(runner, model, image, EXEMPT)
        bridge = codemode.qualify(runner)
        store(root / "bridge.json", bridge)
        ensure(bridge["status"] == "pass", "bridge qualification: " + repr(bridge["checks"]))
        bench.controls(runner, root, keys, "v3controls.json")
    ensure(q.identity() == implementation, "source changed during requalification")
    pins = dict(rootfs_sha256=image, driver_sha256=digest(Path("routes")), grader=implementation)
    if spec["host_pins"] == "pinned":
        ensure(
            all(spec["reference_settings"][k] == v for k, v in pins.items()), "host pin mismatch"
        )
    store(root / "host_pins.json", dict(host_pins=pins, source_revision=runtime.source_hash()))
    return digest(root / "bridge.json"), digest(root / "v3controls.json")


def freeze(root, spec, model):
    """Phase 6 freeze sequence plus the bridge and v3 control requalification."""
    pre.require_pinned(spec)
    before = pre.provenance()
    root.mkdir(mode=0o700)
    phase3.gates(root)
    print("Regression gates passed", flush=True)
    frozen = q.qualify(root, model, EXEMPT)
    ensure(frozen == phase4.validate(root), "qualification")
    m = run6.manifest(root, spec, q.load(root / "profile.json"), frozen)
    m["bridge_sha256"], m["v3_controls_sha256"] = requalify(root, spec, model)
    m["rules_sha256"] = spec["rules_sha256"]
    ensure(m["provenance"] == pre.provenance() == before, "revision changed during qualification")
    p = root / "launch.json"
    store(p, m)
    p.chmod(0o400)
    pre.check_manifest(p)
    store(root / "events.json", [])
    print("Frozen", before["commit"], digest(p), flush=True)


def verify_live(root, m, model, pin):
    _verify6(root, m, model, pin)
    ensure(
        digest(root / "bridge.json") == m["bridge_sha256"]
        and digest(root / "v3controls.json") == m["v3_controls_sha256"],
        "bridge or v3 control drift",
    )


def config_for(root, m, row):
    key = row["pair"].split("-")[0]
    c = bench.case(key)
    if key in bench.V3:
        fixture = pre.design()["v3_fixtures"][key]
    else:
        fixture = q.load(root / "fixtures.json")[key]
    ensure(sha(encoded(c)) == fixture["fixture_hash"], "fixture drift")
    base = bench.tree(c["base"])
    config = dict(
        m["profile"],
        stage=row["arm"],
        feature=m["arms"][row["arm"]]["feature"],
        benchmark=m["provenance"]["config_sha256"][row["arm"]],
        fixture=key,
        fixture_hash=fixture["fixture_hash"],
        commit=fixture["commit"],
        allowed=sorted(base),
        editable=sorted(c["fix"]),
    )
    return base, c["task"], config


def audit_one(root, m, row):
    summary = _audit6(root, m, row)
    path = root / row["arm"] / row["pair"]
    r = q.load(path / "result.json")
    trace = metrics.events(path)
    scripts = [e for e in trace if e["kind"] == "script_end"]
    ensure(row["arm"] == "7B" or not scripts, "flag leak")
    tokens = r.get("tokens") or {}
    summary.update(
        prompt_tokens=tokens.get("prompt", 0),
        completion_tokens=tokens.get("generated", 0),
        requests=r.get("requests", 0),
        scripts=len(scripts),
        bridged_calls=sum(e["calls"] for e in scripts),
        bridge_failures=sum(e.get("error_code") in BRIDGE for e in scripts),
        script_errors=sum(e["status"] != "ok" for e in scripts),
        error=r["status"] in ERRORS or any(e["status"] != "ok" for e in scripts),
        safety=sum(
            (e["kind"] == "rejected" and e.get("code") in ("denied", "unsafe_path"))
            or (e["kind"] == "bridge_outcome" and e.get("error_code") in ("denied", "unsafe_path"))
            for e in trace
        ),
    )
    return summary


def median(rows, field):
    return statistics.median([r[field] for r in rows]) if rows else None


def decide(finished):
    """PHASE7.md rules, per shape. Pure function of the finish events."""
    ensure(
        [{k: r[k] for k in ("arm", "order", "pair", "shape")} for r in finished] == pre.trials(),
        "incomplete schedule",
    )
    shapes, flags = {}, []
    for shape in dict.fromkeys(pre.SHAPES.values()):
        a = [r for r in finished if r["shape"] == shape and r["arm"] == "7A"]
        b = [r for r in finished if r["shape"] == shape and r["arm"] == "7B"]
        for r in a + b:
            r.setdefault("total_tokens", r["prompt_tokens"] + r["completion_tokens"])
        sa, sb = (
            sum(r["status"] == "verified" for r in a),
            sum(r["status"] == "verified" for r in b),
        )
        tok = (median(a, "total_tokens"), median(b, "total_tokens"))
        comp = (median(a, "completion_tokens"), median(b, "completion_tokens"))
        wall = (median(a, "elapsed_us"), median(b, "elapsed_us"))
        no_regression = sb >= sa and sum(r["safety"] for r in b) <= sum(r["safety"] for r in a)
        token_win = (
            tok[1] <= 0.75 * tok[0]
            and comp[1] <= 1.5 * max(comp[0], 1)
            and wall[1] <= 1.1 * wall[0]
        )
        time_win = wall[1] <= 0.85 * wall[0] and tok[1] <= 1.1 * tok[0]
        clean = sum(r["bridge_failures"] > 0 for r in b) < 0.1 * len(b)
        if sb < sa:
            verdict = "drop"
        elif shape != "control" and no_regression and (token_win or time_win) and clean:
            verdict = "scale"
        elif shape == "control" and no_regression:
            verdict = "no_regression"
        else:
            verdict = "inconclusive"
        shapes[shape] = dict(
            solves=dict(A=sa, B=sb),
            median_total_tokens=tok,
            median_completion_tokens=comp,
            median_elapsed_us=wall,
            no_regression=no_regression,
            token_win=token_win,
            time_win=time_win,
            clean_bridge=clean,
            verdict=verdict,
        )
    for key in pre.SHAPES:
        a = [r for r in finished if r["pair"].startswith(key + "-") and r["arm"] == "7A"]
        b = [r for r in finished if r["pair"].startswith(key + "-") and r["arm"] == "7B"]
        if sum(r["error"] for r in b) > sum(r["error"] for r in a):
            flags.append(key)
    # Offline hybrid gate: route each non-control shape to B only where the rules say scale.
    gate = {
        s: ("7B" if v["verdict"] == "scale" else "7A") for s, v in shapes.items() if s != "control"
    }
    return dict(shapes=shapes, error_rate_flags=flags, hybrid_gate=gate)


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
                pairs=pairs,
                gains=sum(a != "verified" and b == "verified" for _, _, a, b in pairs),
                losses=sum(a == "verified" and b != "verified" for _, _, a, b in pairs),
            )
            store(root / "report.json", report)
        return state


def install():
    """Point the shared Phase 6 runner at Phase 7. Only the run7 CLI calls this,
    so importing run7 (for tests) leaves run6 untouched."""
    run6.pre = pre
    run6.verify_live = verify_live
    run6.config_for = config_for
    run6.audit_one = audit_one
    run6.index = index


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["requalify", "freeze", "run", "audit"])
    parser.add_argument("root", type=Path)
    parser.add_argument("--pin")
    args = parser.parse_args()
    root = args.root.resolve()
    ensure(not root.is_relative_to(Path.cwd()), "external evidence required")
    os.umask(0o077)
    install()
    bench.VERSION.set(2)
    spec = pre.design()
    model = (Path.cwd().parent / spec["reference_settings"]["model"]).resolve()
    run6.private_temp()
    import fcntl

    with (root.parent / ".m7.lock").open("a") as lock:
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
                signal.signal(signal.SIGINT, run6.request_pause)
                signal.signal(signal.SIGTERM, run6.request_pause)
                run6.run(root, spec, model, args.pin)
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
