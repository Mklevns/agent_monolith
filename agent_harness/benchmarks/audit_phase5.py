"""Read-only campaign checks. Reconstruct each SQLite index in a disposable copy."""

import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from .. import runtime
from ..common import require
from ..interventions import ARMS
from . import metrics, phase4
from . import phase5 as p
from .benchmark import SCHEDULE, VERSION
from .qualification import load


def audit(root):
    token = VERSION.set(2)
    try:
        return check(root)
    finally:
        VERSION.reset(token)


def check(root):
    require(load(root / "design.json") == p.schedule(), "schedule")
    summaries = load(root / "decisions.json")
    seen = set()
    for stage, flag in ARMS.items():
        if summaries[stage]["status"] == "skipped":
            require(stage == "5E", "unexpected skip")
            continue
        path = root / stage
        meta = load(path / "manifest.json")
        exp = meta["experiment"]
        require(exp["stage"] == stage and exp["feature"] == flag, "mix")
        require(
            meta["assets"] == phase4.revision()
            and meta["profile"]["source_revision"] == runtime.source_hash(),
            "revision mismatch",
        )
        if not flag:
            baseline = meta
            control = load(path / "report.json")
        require(
            meta["profile_hash"] == baseline["profile_hash"]
            and meta["qualification"] == baseline["qualification"],
            "unmatched profile",
        )
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "copy"
            shutil.copytree(path, target)
            metrics.audit(target, True)
            report = load(target / "report.json")
            require(report["eligible"] and report == load(path / "report.json"), "report drift")
            with (
                closing(sqlite3.connect(f"file:{path}/baseline.sqlite?mode=ro", uri=True)) as old,
                closing(sqlite3.connect(target / "baseline.sqlite")) as new,
            ):
                for table in (
                    "suites",
                    "fixtures",
                    "controls",
                    "attempts",
                    "requests",
                    "tool_events",
                    "gpu_samples",
                ):
                    sql = "SELECT * FROM " + table + " ORDER BY 1,2,3"
                    require(list(old.execute(sql)) == list(new.execute(sql)), table)
        d = p.details(path)
        require(d == load(path / "diagnostics.json"), "diagnostic drift")
        for tag in SCHEDULE:
            p.validate_experiment(exp, tag)
            require((stage, tag) not in seen, "duplicate")
            seen.add((stage, tag))
            attempt = path / "attempts" / tag
            rows = metrics.events(attempt)
            r = load(attempt / "result.json")
            require(
                r["teardown_complete"] and len([e for e in rows if e["kind"] == "terminal"]) == 1,
                "terminal",
            )
            require(r["requests"] <= 30 and r["elapsed_s"] < 1200, "budget")
            require(".agent_notes.md" not in r["changed_paths"], "note leak")
            for kind, arm in (
                ("note", "5F.1"),
                ("public_check", "5D"),
                ("early_check", "5B"),
                ("rebuild", "5F.2"),
                ("finish_hint", "5E"),
            ):
                require(
                    stage == arm or not any(e["kind"] == kind for e in rows),
                    "cross-treatment event",
                )
            if d[tag]["early"]:
                e = next(e for e in rows if e["kind"] == "early_check")
                terminal = next(e for e in rows if e["kind"] == "termination")
                require(terminal["remaining"] > 0 and e["remaining_s"] >= 5, "out of budget")
                require(
                    not any(x["kind"] in ("request", "intent") for x in rows[e["seq"] + 1 :]),
                    "replayed call",
                )
                if d[tag]["discarded"]:
                    changes = [x["tree"] for x in rows if x["kind"] in ("begin", "outcome")]
                    require(changes[-1] == changes[-2] == e["checkpoint"], "scope")
        if not flag:
            ref = d
        else:
            pair = load(path / "comparison.json")
            require(
                pair["control"] == baseline["suite"] and exp["control_id"] == baseline["suite"],
                "control mismatch",
            )
            for tag in SCHEDULE:
                require(
                    pair["pairs"][tag]
                    == dict(
                        control=ref[tag],
                        candidate=d[tag],
                        delta=int(d[tag]["status"] == "verified")
                        - int(ref[tag]["status"] == "verified"),
                    ),
                    "pair drift",
                )
            require(
                p.decision(control, report, pair["activated"])
                == summaries[stage]["recommendation"],
                "decision",
            )
        print(stage, report["verified"], "verified, all seven SQLite tables matched", flush=True)
    print(len(seen), "trial keys audited")


def main() -> None:
    import sys

    audit(Path(sys.argv[1]))


if __name__ == "__main__":
    main()
