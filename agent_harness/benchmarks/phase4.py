"""M4 CLI. Qualification and scoring must run on the Fedora GPU host."""

import argparse
import json
import shutil
import sys
import time
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

from .. import runtime
from ..common import digest, encoded, ensure, sha
from ..journal import store
from ..sandbox import Runner
from . import benchmark as bench
from . import phase3
from . import qualification as q
from .sweep import memory_stats, monitor


def utc():
    return datetime.now(timezone.utc).isoformat()


def revision():
    return sha(
        encoded(
            {
                str(p): digest(p)
                for p in [*Path("tests").glob("*.py"), *bench.DIR.glob("*")]
                if p.is_file()
            }
        )
    )


def validate(qualification):
    record = q.load(qualification / "qualification.json")
    ensure(
        record["status"] == "pass"
        and record["controls"] == 40
        and record["implementation"] == q.identity(),
        "stale qualification",
    )
    for p in ("controls.json", "profile.json", "fixtures.json", "preflight.json"):
        ensure(record["hashes"][p] == digest(qualification / p), "qualification integrity")
    ensure(bench.plan() == q.load(qualification / "fixtures.json"), "fixture drift")
    return record


def attempt(root, runner, model, profile, tag, registry, profile_hash):
    key = tag.split("-")[0]
    c = bench.development(key)
    ensure(
        tag in bench.SCHEDULE and sha(encoded(c)) == registry[key]["fixture_hash"], "invalid trial"
    )
    base = bench.tree(c["base"])
    config = dict(
        profile,
        benchmark=profile_hash,
        fixture=key,
        fixture_hash=registry[key]["fixture_hash"],
        commit=registry[key]["commit"],
        allowed=sorted(base),
        editable=sorted(c["fix"]),
    )
    path = root / "attempts" / tag
    begin = utc()
    t = time.monotonic_ns()
    with monitor(root / "attempts") as samples:
        r = runtime.one(
            path.parent, tag, runner, model, base, c["task"], config, verifier=bench.grade
        )
    finish = time.monotonic_ns()
    (path.parent / "gpu.json").replace(path / "gpu.json")
    try:
        gpu = memory_stats(samples)
    except ValueError:
        gpu = None
    record = dict(
        tag=tag,
        started=begin,
        ended=utc(),
        start_ns=t,
        end_ns=finish,
        elapsed_us=(finish - t) // 1000,
        gpu=gpu,
        profile=profile_hash,
        status=r["status"],
        hashes={p.name: digest(p) for p in path.iterdir() if p.is_file()},
    )
    store(path / "record.json", record)
    print(tag, r["status"], r["requests"], "requests", round(r["elapsed_s"], 1), "s", flush=True)
    return record


def run(root, model, qualification, experiment=None):
    from . import metrics

    frozen = validate(qualification)
    phase3.gates(root)
    registry = bench.plan()
    for f in (
        "controls.json",
        "preflight.json",
        "fixtures.json",
        "qualification.json",
        "profile.json",
    ):
        shutil.copyfile(qualification / f, root / f)
    r = Runner(q.ROOT)
    r.benchmark_scope = True
    with r.lock():
        profile = q.profile(r, model, frozen["image"])
        stable = {
            k: v
            for k, v in profile.items()
            if k not in ("image_id", "model_identity", "flags", "source_revision")
        }
        stable.update(
            flags=profile["flags"][2:],
            fixtures=sha(encoded(registry)),
            schedule=bench.SCHEDULE,
            grader=frozen["implementation"],
        )
        meta = dict(
            version=1,
            mode="live",
            suite=root.name,
            parent=q.PARENT,
            profile=profile,
            comparison=stable,
            profile_hash=sha(encoded(stable)),
            assets=revision(),
            qualification=sha(encoded(frozen)),
            created=utc(),
        )
        if experiment:
            ensure(bench.VERSION.get() == 2, "benchmark version")
            if experiment["stage"] != "5A":
                ensure(
                    experiment["control_hash"] == meta["profile_hash"], "control environment drift"
                )
            profile.update(experiment)
            meta["experiment"] = experiment
            meta["suite"] = root.parent.name + "-" + root.name
        store(root / "manifest.json", meta)
        store(root / "schedule.json", bench.SCHEDULE)
        (root / "attempts").mkdir(mode=0o700)
        metrics.initialize(root)
        done = {}
        for i, tag in enumerate(bench.SCHEDULE):
            ensure(meta["assets"] == revision(), "asset drift")
            if experiment:
                from .phase5 import validate_experiment

                validate_experiment(experiment, tag)
            print(f"[{i + 1}/24]", end=" ", flush=True)
            row = attempt(root, r, model, profile, tag, registry, meta["profile_hash"])
            done[tag] = digest(root / "attempts" / tag / "record.json")
            store(root / "progress.json", done)
            metrics.insert(root, tag)
            if (
                row["status"] in ("interrupted", "unknown_execution_state", "infrastructure_error")
                or r.journal.exists()
            ):
                break
        store(
            root / "finish.json",
            dict(ended=utc(), records=done, manifest=digest(root / "manifest.json")),
        )
    return metrics.audit(root)


def main(argv):
    parser = argparse.ArgumentParser(prog="python3 -m agent_harness phase4")
    configure(parser)
    return cli(parser.parse_args(argv), parser)


def configure(parser):
    parser.set_defaults(handler=cli, parser=parser)
    subs = parser.add_subparsers(dest="action", required=True)
    for command in ("plan", "qualify", "run", "audit", "report"):
        p = subs.add_parser(command)
        p.add_argument("--json", action="store_true")
        if command in ("qualify", "run"):
            p.add_argument("--model", type=Path)
        if command == "run":
            p.add_argument("--qualification", type=Path, required=True)
        if command in ("audit", "report"):
            p.add_argument("suite", type=Path)
        if command == "audit":
            p.add_argument("--rebuild", action="store_true")


def cli(args, parser):
    root = None
    try:
        with redirect_stdout(sys.stderr):
            ensure(
                Path.cwd() == Path(__file__).resolve().parents[2], "use the trusted project root"
            )
            if args.action == "plan":
                result = dict(status="pass", fixtures=bench.plan(), schedule=bench.SCHEDULE)
            elif args.action in ("qualify", "run"):
                model = q.resolve_model(args.model, parser)
                root = Path("evidence/M4") / (args.action + "-" + str(time.time_ns()))
                root.mkdir(mode=0o700, parents=True)
                print("Evidence", root, flush=True)
                result = (
                    q.qualify(root, model)
                    if args.action == "qualify"
                    else run(root, model, args.qualification)
                )
            else:
                from . import metrics

                result = metrics.audit(args.suite, getattr(args, "rebuild", False))
    except (Exception, KeyboardInterrupt) as exc:
        result = dict(status="blocked", reason=f"{type(exc).__name__}: {exc}"[:1600])
        if root:
            store(root / "failure.json", result)
    if root:
        result["evidence_dir"] = str(root)
    print(json.dumps(result, indent=None if args.json else 2))
    return 0 if result["status"] == "pass" else 7
