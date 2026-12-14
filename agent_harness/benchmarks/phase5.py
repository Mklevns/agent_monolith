"""Phase 5 single-flag comparisons with paired, independently audited evidence."""

import argparse
import json
import shutil
import tempfile
import time
from collections import Counter
from pathlib import Path

from .. import runtime
from ..common import digest, encoded, ensure, sha
from ..interventions import ARMS
from ..journal import store
from . import benchmark as b
from . import metrics, phase4
from . import qualification as q
from .qualification import load
from .replay5 import historical, reminder_turn

SCHEDULE = Path("Phase5-Trial-Schedule.json")
ROOT = Path("evidence/M5")


def v2_hash():
    return sha(encoded({f.name: digest(f) for f in sorted(Path("benchmarks/v2").glob("*.json"))}))


def schedule():
    spec = load(SCHEDULE)
    ensure(
        spec["settings"]
        == dict(
            seed=42,
            temperature=0,
            context=32768,
            slots=1,
            max_requests=30,
            max_generation_tokens=2048,
            deadline_seconds=1200,
            fresh_process=True,
        ),
        "budget drift",
    )
    ensure([s["stage"] for s in spec["stages"]] == list(ARMS), "stage drift")
    for stage in spec["stages"]:
        name = stage["stage"]
        feature = ARMS[name]
        ensure(stage["enabled_flags"] == ([feature] if feature else []), "invalid feature set")
        ensure(
            stage["trials"]
            == [
                dict(
                    trial_id=name + "/" + tag,
                    ordinal=i,
                    pair_key=tag,
                    control_trial="5A/" + tag if feature else None,
                )
                for i, tag in enumerate(b.SCHEDULE, 1)
            ],
            "schedule drift",
        )
    return spec


def validate_experiment(exp, tag):
    ensure(
        tag in b.SCHEDULE and tag[:2] in b.DEV and b.VERSION.get() == 2, "sealed or invalid trial"
    )
    ensure(exp["stage"] in ARMS and ARMS[exp["stage"]] == exp["feature"], "invalid treatment")
    ensure(exp["schedule_hash"] == digest(SCHEDULE) and exp["v2"] == v2_hash(), "design drift")
    ensure(exp["source"] == runtime.source_hash(), "runtime revision changed")


def qualify(root, model):
    from .stress5 import probes

    schedule()
    store(root / "replay.json", historical())
    q.qualify(root, model)
    probes(root, model)


def checkcopy(root):
    with tempfile.TemporaryDirectory() as td:
        target = Path(td) / "copy"
        shutil.copytree(root, target)
        r = metrics.audit(target, True)
        ensure(
            r["eligible"] and load(root / "report.json") == load(target / "report.json"),
            "audit mismatch",
        )


def details(root):
    report = load(root / "report.json")
    meta = load(root / "manifest.json")
    ensure(report["eligible"] and meta["mode"] == "live", "not comparable")
    data = {}
    for tag in b.SCHEDULE:
        p = root / "attempts" / tag
        r = load(p / "result.json")
        cfg = load(p / "manifest.json")["config"]
        ensure(
            cfg["feature"] == meta["experiment"]["feature"]
            and cfg["stage"] == meta["experiment"]["stage"],
            "flag mismatch",
        )
        events = metrics.events(p)
        counts = Counter(e["kind"] for e in events)
        denied = sum(e.get("code") == "denied" for e in events)
        discarded = sum(e.get("error_code") == "discarded_snapshot" for e in events)
        last = max((e["request"] for e in events if e["kind"] == "checkpoint_change"), default=None)
        early = bool(r.get("early_check"))
        if early:
            entry = next(e for e in events if e["kind"] == "early_check")
            checkpoint = next(e["tree"] for e in reversed(events) if e["kind"] == "outcome")
            ensure(
                cfg["feature"] == "verify_on_stop"
                and counts["early_check"] == 1
                and counts["final"] == 0
                and entry["remaining_s"] >= 5
                and entry["limit_s"] <= 60
                and entry["checkpoint"] == checkpoint
                and r["teardown_complete"]
                and entry["patch"] == r["patch_sha256"],
                "unsafe promotion",
            )
        if r["status"] == "verified":
            c = b.development(tag[:2])
            checks = [[c["command"], 0, c["expected"], ""], *c.get("cli", [])]
            ensure(
                checks
                == [
                    [v["command"], v["exit_code"], v["stdout"], v["stderr"]]
                    for v in r["verification"]["checks"]
                ],
                "oracle mismatch",
            )
            ensure(r["elapsed_s"] < 1200 and r["teardown_complete"], "deadline or cleanup")
        generation = r["generation_status"]
        reason = r.get("generation_reason", "final")
        if (reason == "three malformed replies" and denied == 3) or reason == "five denied paths":
            reason = "denied path limit"
        data[tag] = dict(
            status=r["status"],
            generation=generation,
            reason=reason,
            requests=r["requests"],
            after_change=r["requests"] - last if last else None,
            denied=denied,
            rejected_other=counts["rejected"] - denied,
            discarded=discarded,
            protected=sum(e.get("error_code") == "protected_path" for e in events),
            noop=sum(e.get("status") == "noop" for e in events if e["kind"] == "outcome"),
            checks=counts["public_check"],
            hook_us=sum(e["us"] for e in events if e["kind"] == "public_check"),
            hints=counts["finish_hint"],
            notes=counts["note"],
            rebuilds=counts["rebuild"],
            early=early,
            recovered=early and r["status"] == "verified",
            skip=r.get("skip"),
            verification_s=r["timing_s"]["verification"],
            exposure=reminder_turn(events),
        )
    return data


def decision(c, a, active=True):
    losses = [k for k in b.DEV if c["by_task"][k] - a["by_task"][k] >= 2]
    if (
        not active
        or not a["eligible"]
        or not c["eligible"]
        or None in (a["solves_per_hour"], c["solves_per_hour"])
    ):
        return "insufficient evidence"
    if losses or a["solves_per_hour"] < c["solves_per_hour"]:
        return "leave off"
    if a["verified"] > c["verified"] or (
        a["verified"] == c["verified"] and a["median_s"] <= 0.9 * c["median_s"]
    ):
        return "advance"
    return "leave off"


def compare(control, candidate):
    cm, am = [load(x / "manifest.json") for x in (control, candidate)]
    ensure(
        cm["profile_hash"] == am["profile_hash"]
        and cm["assets"] == am["assets"]
        and cm["profile"]["source_revision"] == am["profile"]["source_revision"]
        and cm["qualification"] == am["qualification"]
        and am["experiment"]["control_id"] == cm["suite"],
        "unmatched configuration",
    )
    c, a = [load(x / "report.json") for x in (control, candidate)]
    left, right = details(control), details(candidate)
    stage = am["experiment"]["stage"]

    def sums(data, key):
        return sum(x[key] or 0 for x in data.values())

    feature = {
        "5B": "early",
        "5D": "checks",
        "5E": "hints",
        "5F.1": "notes",
        "5F.2": "rebuilds",
    }.get(stage)
    active = sums(right, feature) > 0 if feature else True
    if stage == "5C":
        active = any(sums(right, k) < sums(left, k) for k in ("denied", "discarded"))
    if stage == "5E":
        active = active and sums(right, "after_change") < sums(left, "after_change")
    pairs = {
        tag: dict(
            control=left[tag],
            candidate=right[tag],
            delta=int(right[tag]["status"] == "verified") - int(left[tag]["status"] == "verified"),
        )
        for tag in b.SCHEDULE
    }
    result = dict(
        control=cm["suite"],
        candidate=am["suite"],
        recommendation=decision(c, a, active),
        gains=[k for k, v in pairs.items() if v["delta"] == 1],
        losses=[k for k, v in pairs.items() if v["delta"] == -1],
        activated=active,
        pairs=pairs,
    )
    store(candidate / "comparison.json", result)
    return result["recommendation"]


def campaign(root, model, qualification, previous=None):
    spec = schedule()
    store(root / "design.json", spec)
    phase4.validate(qualification)
    stress = load(qualification / "stress.json")
    ensure(
        len(stress["P2"]) == 3
        and stress["bash_only"]["status"] == "verified"
        and len(stress["long"]) == 4,
        "stress qualification",
    )
    ensure(load(qualification / "replay.json")["historical"]["verified"] == 14, "M4 replay")
    source = runtime.source_hash()
    control = root / "5A"
    if previous:
        ensure(load(previous / "design.json") == spec, "design changed")
        old = load(previous / "5A" / "manifest.json")
        ensure(
            old["profile"]["source_revision"] == source
            and old["assets"] == phase4.revision()
            and old["qualification"] == sha(encoded(load(qualification / "qualification.json"))),
            "new control required",
        )
    report = {}
    for stage, flag in ARMS.items():
        if stage == "5E":
            rows = details(control)
            if not any(v["exposure"] and v["generation"] != "final" for v in rows.values()):
                report[stage] = dict(status="skipped", reason="no control trigger")
                store(root / "decisions.json", report)
                continue
        dest = root / stage
        if (
            previous
            and (previous / stage / "report.json").exists()
            and load(previous / stage / "report.json")["eligible"]
        ):
            checkcopy(previous / stage)
            shutil.copytree(previous / stage, dest)
            store(dest / "diagnostics.json", details(dest))
            recommendation = compare(control, dest) if flag else "control"
            report[stage] = dict(
                metrics.audit(dest), recommendation=recommendation, original=previous.name
            )
            store(root / "decisions.json", report)
            continue
        dest.mkdir(mode=0o700)
        print("Starting", stage, flag, flush=True)
        exp = dict(
            stage=stage,
            feature=flag,
            schedule_hash=digest(SCHEDULE),
            source=source,
            v2=v2_hash(),
            control_hash=load(control / "manifest.json")["profile_hash"] if flag else None,
            control_id=load(control / "manifest.json")["suite"] if flag else None,
            campaign=root.name,
        )
        validate_experiment(exp, b.SCHEDULE[0])
        result = phase4.run(dest, model, qualification, experiment=exp)
        ensure(result["eligible"], "ineligible suite " + stage)
        checkcopy(dest)
        store(dest / "diagnostics.json", details(dest))
        recommendation = compare(control, dest) if flag else "control"
        report[stage] = dict(result, recommendation=recommendation)
        store(root / "decisions.json", report)
        print(stage, result["verified"], recommendation, flush=True)
    return report


def main(argv):
    p = argparse.ArgumentParser(prog="python3 -m agent_harness phase5")
    configure(p)
    return cli(p.parse_args(argv), p)


def configure(p):
    p.set_defaults(handler=cli, parser=p)
    p.add_argument("action", choices=["qualify", "run", "plan", "audit"])
    p.add_argument("--qualification", type=Path)
    p.add_argument("--suite", type=Path)
    p.add_argument("--previous", type=Path)
    p.add_argument("--model", type=Path)


def cli(args, p):
    ensure(Path.cwd() == Path(__file__).resolve().parents[2], "trusted root required")
    token = b.VERSION.set(2)
    try:
        if args.action == "plan":
            print(json.dumps(schedule()))
            return 0
        if args.action == "audit":
            ensure(args.suite is not None, "set --suite")
            checkcopy(args.suite)
            details(args.suite)
            print("audit passed")
            return 0
        if args.action == "run":
            ensure(args.qualification is not None, "set --qualification")
        model = q.resolve_model(args.model, p)
        root = ROOT / (args.action + "-" + str(time.time_ns()))
        root.mkdir(mode=0o700, parents=True)
        print("Evidence", root, flush=True)
        try:
            if args.action == "qualify":
                qualify(root, model)
            else:
                campaign(root, model, args.qualification, args.previous)
        except (Exception, KeyboardInterrupt) as exc:
            store(root / "failure.json", dict(error=str(exc)[:1000], kind=type(exc).__name__))
            raise
        return 0
    finally:
        b.VERSION.reset(token)
