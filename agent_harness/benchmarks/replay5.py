"""Read-only M4 diagnosis. Recovery and DB reconstruction operate on a copy."""

import os
import shutil
import tempfile
import time
from collections import Counter
from pathlib import Path

from ..common import digest, encoded, ensure, sha
from . import metrics
from .benchmark import SCHEDULE, case, grade, tree
from .qualification import load

OLD = Path(os.environ.get("AGENT_HARNESS_M4_RUN", "evidence/M4/run-1797190681037448470"))
DIAG = Path(
    os.environ.get(
        "AGENT_HARNESS_M4_DIAGNOSTIC", OLD.parent / "diagnostic-1797191374174404386/partial.json"
    )
)


def reminder_turn(rows):
    prev = rows[0]["tree"]
    unchanged = None
    for e in rows:
        if e["kind"] == "intent":
            n = e["request"]
        if e["kind"] != "outcome":
            continue
        if e["tree"] != prev:
            prev = e["tree"]
            unchanged = 0
        elif unchanged is not None:
            unchanged += 1
            if unchanged == 6 and n < rows[-1]["requests"]:
                return n + 1


def matches_archive(rebuilt, archived):
    if rebuilt == archived:
        return True
    # Original M4 reports included gaps between trials in the denominator.
    # Recompute that exact value from audited timestamps, retaining every other field.
    span = rebuilt["wall_s"]
    if not span:
        return False
    legacy = dict(rebuilt, solves_per_hour=3600 * rebuilt["verified"] / span)
    return legacy == archived


def historical():
    with tempfile.TemporaryDirectory() as td:
        copy = Path(td) / OLD.name
        shutil.copytree(OLD, copy)
        audit = metrics.audit(copy, True)
        ensure(
            audit["eligible"]
            and audit["verified"] == 14
            and matches_archive(load(copy / "report.json"), load(OLD / "report.json")),
            "M4 audit mismatch",
        )
    diag = load(DIAG)["checks"]
    wins = {r["patch"] for r in load(OLD / "report.json")["attempts"] if r["status"] == "verified"}
    rejected: Counter[str] = Counter()
    stopped = {}
    exposure = {}
    discarded = 0
    for tag in SCHEDULE:
        path = OLD / "attempts" / tag
        r = load(path / "result.json")
        rows = metrics.events(path)
        rejected.update(e["code"] for e in rows if e["kind"] == "rejected")
        discarded += sum(e.get("error_code") == "discarded_snapshot" for e in rows)
        turn = reminder_turn(rows)
        if turn:
            exposure[tag] = turn
        if r["status"] == "verified":
            continue
        patch = digest(path / "changes.patch")
        check = diag[tag]["diagnostic"]
        ensure(patch == check["patch_sha256"] == r["patch_sha256"], tag)
        stopped[tag] = dict(
            status=r["status"],
            reason=r["stop_reason"],
            patch=patch,
            matched=patch in wins,
            later=check["status"],
        )
    ensure(len(stopped) == 10 and rejected == {"denied": 14} and discarded == 4, "M4 stops")
    ensure(
        sum(v["matched"] for v in stopped.values()) == 3
        and Counter(v["later"] for v in stopped.values()) == {"verified": 9, "failed_checks": 1},
        "M4 diagnostics",
    )
    ensure(
        len(exposure) == 9 and len(set(exposure) & set(stopped)) == 3 and "R3-2" not in exposure,
        "reminder",
    )
    return dict(
        historical=audit,
        rejections=dict(rejected),
        discarded=discarded,
        stopped=stopped,
        exposure=exposure,
    )


def csv_regression(runner):
    c = case("P2")
    config = dict(fixture="P2", fixture_hash=sha(encoded(c)))
    checks = {}
    for tag in ("P2-1", "P2-2", "P2-3"):
        path = OLD / "attempts" / tag
        key = next(e["tree"] for e in reversed(metrics.events(path)) if e["kind"] == "outcome")
        accepted = load(path / "trees" / key)
        ensure(sha(encoded(accepted)) == key, "archived P2 checkpoint")
        info = dict(load(path / "result.json"), patch_path=str(path / "changes.patch"))
        verdict = grade(runner, tree(c["base"]), accepted, info, config, time.monotonic() + 60)
        row = verdict["checks"][0]
        ensure(
            verdict["status"] == "failed_checks"
            and row["exit_code"] == 0
            and not row["stderr"]
            and row["stdout"].splitlines()[0] == c["expected"].splitlines()[0]
            and row["stdout"].splitlines()[1] != c["expected"].splitlines()[1],
            "CSV regression",
        )
        checks[tag] = verdict
    return checks
