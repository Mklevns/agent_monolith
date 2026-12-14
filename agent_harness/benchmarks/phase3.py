"""Pinned six-trial suite and scripted acceptance gates."""

import json
import subprocess
import sys
from pathlib import Path

from ..cli import command_report, emit
from ..common import encoded, ensure, sha
from ..journal import store
from ..runtime import one, preflight, production_profile, source_hash
from ..sandbox import Runner
from .fixtures import CASES, fixtures

ORDER = ("P1", "R1") * 3
TASKS = {
    "P1": "Fix page.py so page(items, index, size) returns the correct zero-based page, including partial and empty pages. Preserve the API. Only page.py is editable.",
    "R1": "Fix first.rs so first safely handles empty slices and returns the first element when present. Preserve the public API. Only first.rs is editable.",
}


def batch(root, runner, model, manifest, controls):
    manifest = production_profile(runner, manifest)
    store(root / "baseline.json", manifest)
    attempts = []
    config_hash = sha(encoded(manifest))
    for index, key in enumerate(ORDER):
        tag = f"{key}-{index // 2 + 1}"
        name, src = CASES[key][:2]
        config = dict(
            manifest, fixture=key, commit=controls[key]["commit"], allowed=[name], editable=[name]
        )
        print(f"[{index + 1}/6] {tag}", file=sys.stderr, flush=True)
        r = one(root, tag, runner, model, {name: [False, src]}, TASKS[key], config)
        r.update(fixture=key, attempt=index // 2 + 1, baseline_hash=config_hash)
        # Keep free-form responses and check output in the private attempt directory.
        attempts.append({k: v for k, v in r.items() if k not in ("answer", "verification")})
        print(tag, r["status"], r["stop_reason"], file=sys.stderr, flush=True)
        store(root / "progress.json", attempts)
        if r["status"] in ("interrupted", "unknown_execution_state") or runner.journal.exists():
            break
    wins = {
        key: sum(a["fixture"] == key and a["status"] == "verified" for a in attempts)
        for key in TASKS
    }
    ok = len(attempts) == 6 and min(wins.values()) > 0
    status = "verified" if ok else "failed_checks"
    for failure in ("infrastructure_error", "interrupted", "unknown_execution_state"):
        if any(a["status"] == failure for a in attempts):
            status = failure
    return dict(
        status=status,
        run_id=root.name,
        baseline_hash=config_hash,
        attempts=attempts,
        verified_by_task=wins,
        verified_total=sum(wins.values()),
        evidence_dir=str(root),
        stop_reason="suite completed" if len(attempts) == 6 else "suite halted for safety",
        **{"M3-04": "pass" if status == "verified" else "fail"},
    )


def gates(root):
    with (root / "tests.log").open("w") as log:
        p = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=180,
        )
    output = (root / "tests.log").read_text()
    required = (
        "test_malformed",
        "test_crash_after_write",
        "test_intent_io_failure",
        "test_torn_and_corrupt",
        "test_strikes_and_reset",
        "test_global_limit",
        "test_clock",
        "test_context_and_mismatch",
        "test_false_claim_and_patch_integrity",
        "test_cli_statuses",
        "test_graded_batch_with_scripted_driver",
        "test_production_stop",
        "test_production_no_check",
        "test_smoke_safe_stop",
    )
    passed = {
        line.split()[0]
        for line in output.splitlines()
        if "(test_phase3.Gates." in line and line.endswith(" ... ok")
    }
    ensure(
        p.returncode == 0 and set(required) <= passed,
        "scripted tests failed or missing; see tests.log",
    )
    return {f"M3-0{i}": "pass" for i in (1, 2, 3)}


def execute(args, root):
    ensure(
        Path.cwd() == Path(__file__).resolve().parents[2], "run from the trusted harness directory"
    )
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    print("Evidence", root, file=sys.stderr, flush=True)
    revision = source_hash()
    results = gates(root)
    results.update(source_revision=revision, command=sys.argv, tests_log=str(root / "tests.log"))
    store(root / "gates.json", results)
    if args.self_test:
        return dict(
            **results,
            status="pass",
            stop_reason="scripted gates only; no live trials",
            evidence_dir=str(root),
            attempts=[],
        )
    models = [args.model] if args.model else list(Path(".").glob("*.gguf"))
    ensure(len(models) == 1 and models[0].is_file(), "select a single GGUF with --model")
    model = models[0].resolve()
    runner = Runner(Path(".m1-cache"))
    with runner.lock():
        profile = preflight(runner, model, production=None)
        ensure(profile["source_revision"] == revision, "source changed since startup")
        controls = fixtures(root, runner)
        store(root / "controls.json", controls)
        profile.update(
            order=ORDER, tasks=TASKS, commits={k: v["commit"] for k, v in controls.items()}
        )
        return {**results, **batch(root, runner, model, profile, controls)}


def record_blockers(root, report):
    if (root / "gates.json").exists():
        progress = root / "progress.json"
        attempts = json.loads(progress.read_text()) if progress.exists() else []
        report.update(
            json.loads((root / "gates.json").read_text()), attempts=attempts, **{"M3-04": "blocked"}
        )


def print_counts(report):
    if "verified_by_task" in report:
        for key, count in report["verified_by_task"].items():
            print(key, f"{count}/3 verified")
        print("Total", f"{report['verified_total']}/6 verified")


def cli(args, parser):
    return emit(command_report(args, execute, record_blockers), args.json, print_counts)
