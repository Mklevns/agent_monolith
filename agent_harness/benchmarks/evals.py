"""Evaluation runs: one manifest per run, sealed blind tiers, summaries and paired comparison.

    agent-harness eval run SET DIR [--rounds N] [--model GGUF] [--cycle ID]
    agent-harness eval summary DIR [--json]
    agent-harness eval compare CONTROL CANDIDATE
    agent-harness eval show DIR ATTEMPT
    agent-harness eval decide go|no-go DIR [DIR ...] --cycle ID [--note TEXT]

A task set is benchmarks/sets/<id>.json. Its tier is dev, holdout or external. Runs of the
last two are sealed: `show` refuses their transcripts until `decide` has recorded a go or
no-go for the run. The seal is a tool rule and owner-only directories, not encryption.

Scores at temperature 0 are not repeatable on this host, so a stored number is a weak
baseline. Compare a candidate with a control run made the same day (`compare` says when
two runs differ in model, image, task set or date).
"""

import argparse
import json
import os
import subprocess
import tempfile
import time
from collections import Counter
from pathlib import Path

from ..common import Record, digest, encoded, ensure, sha
from ..journal import store
from ..snapshot import commit, init, manifest, materialize, snapshot
from ..verify import applied
from . import benchmark as bench

SETS = Path("benchmarks/sets")
TIERS = ("dev", "holdout", "external")
SEALED = ("holdout", "external")
SCHEMA = 1


# ---------------------------------------------------------------- task sets


def load_set(name: str, root: Path = SETS) -> tuple[Record, dict[str, Record]]:
    """Return the set specification and its cases. Refuse a frozen set whose content changed."""
    spec = json.loads((root / (name + ".json")).read_text())
    ensure(spec.get("id") == name and spec.get("tier") in TIERS, "invalid task set header")
    tasks = spec.get("tasks")
    ensure(isinstance(tasks, list) and tasks and len(set(tasks)) == len(tasks), "invalid task list")
    folder = spec.get("directory")
    cases: dict[str, Record] = {}
    token = bench.VERSION.set(spec.get("fixture_version", 2))
    try:
        for key in tasks:
            ensure(isinstance(key, str) and key.isalnum(), "invalid task id")
            cases[key] = (
                json.loads((Path(folder) / (key + ".json")).read_text())
                if folder
                else bench.case(key)
            )
    finally:
        bench.VERSION.reset(token)
    frozen = spec.get("frozen")
    if spec["tier"] in SEALED:
        ensure(isinstance(frozen, dict), "a blind set must be frozen before it is run")
    if frozen is not None:
        actual = {key: sha(encoded(case)) for key, case in cases.items()}
        ensure(frozen == actual, "task set changed after it was frozen")
    return spec, cases


def registry(cases: dict[str, Record]) -> dict[str, Record]:
    """Fixture, task and grader identities, as benchmark.plan computes them."""
    result = {}
    for key, c in cases.items():
        base = bench.tree(c["base"])
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            init(root)
            materialize(root, base)
            rev = commit(root)
            ensure(snapshot(root, rev, set(base)) == base, key)
        ensure(set(c["fix"]) <= set(base) and not set(c["hidden"]) & set(base), key)
        result[key] = dict(
            commit=rev,
            fixture_hash=sha(encoded(c)),
            inputs=manifest(base),
            editable=sorted(c["fix"]),
            task_hash=sha(c["task"].encode()),
            grader_hash=sha(encoded([c["hidden"], c["command"], c["expected"], c.get("cli")])),
        )
    return result


def grader(c: Record):
    """benchmark.grade for a case held in memory, so sets outside benchmarks/v1-v3 work."""

    def grade(runner, base, expected, info, config, deadline, clock=time.monotonic):
        ensure(
            sha(encoded(c)) == config["fixture_hash"] and bench.tree(c["base"]) == base,
            "fixture drift",
        )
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
        return dict(bench.check(runner, c, clean, deadline, clock), patch_sha256=sha(data))

    return grade


# ---------------------------------------------------------------- manifest


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True).strip()


def provenance() -> Record:
    return dict(
        commit=git("rev-parse", "HEAD"),
        tree=git("rev-parse", "HEAD^{tree}"),
        dirty=bool(git("status", "--porcelain")),
    )


def build_manifest(
    spec, entries, profile, image, rounds, cycle, harness, helpers, verified, fallbacks=0
):
    from ..agent import CALM_AFTER, FALLBACK_TEMPERATURE
    from ..output import CHARS, LARGE_CHARS, LARGE_TOKENS, TOKENS

    tasks = [
        dict(id=key, fixture_hash=e["fixture_hash"], grader_hash=e["grader_hash"])
        for key, e in entries.items()
    ]
    return dict(
        schema=SCHEMA,
        run_id=time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + "-" + spec["id"],
        cycle_id=cycle,
        created=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        harness=dict(harness, source_hash=profile["source_revision"]),
        image=dict(
            rootfs_sha256=profile["rootfs_sha256"],
            benchmark_rootfs_sha256=image,
            image_id=profile["image_id"],
            helpers=helpers,
            verified_by=verified,
        ),
        model=dict(
            name=profile["model"],
            sha256=profile["model_sha256"],
            template_sha256=profile["template_sha256"],
            build=profile.get("build"),
            driver_sha256=profile["driver_sha256"],
            context=profile["context"],
            flags=profile["flags"],
        ),
        sampling=dict(
            temperature=profile["temperature"],
            seed=profile["seed"],
            max_requests=profile["max_requests"],
            seconds=profile["seconds"],
            generate=profile["generate"],
        ),
        loop_breaker=dict(
            enabled=True,
            stage_1="repeat answered with a notice and the earlier result, temperature 0",
            fallback=dict(
                enabled=fallbacks > 0,
                temperature=FALLBACK_TEMPERATURE,
                max_per_attempt=fallbacks,
                seed_rule="base seed + fallback index",
            ),
            disarm_after_fresh_calls=CALM_AFTER,
        ),
        task_set=dict(
            id=spec["id"],
            tier=spec["tier"],
            manifest_sha256=sha(encoded(tasks)),
            tasks=tasks,
            rounds=rounds,
        ),
        features=dict(
            verify_on_stop=True,
            scratch=True,
            carry=True,
            result_limits=dict(standard=[CHARS, TOKENS], large=[LARGE_CHARS, LARGE_TOKENS]),
        ),
        sealed=spec["tier"] in SEALED,
    )


# ---------------------------------------------------------------- run


def run(
    name: str,
    out: Path,
    model: Path,
    rounds: int,
    cycle: str | None,
    unverified: bool,
    fallbacks: int = 0,
):
    from .. import runtime
    from ..sandbox import Runner
    from . import benchmark_image
    from . import qualification as q
    from .pins import PIN, ROOTFS_HELPERS, VERIFIED_IMAGES
    from .run6 import private_temp

    out = out.resolve()
    ensure(not out.exists(), "evidence directory already exists")
    ensure(not out.is_relative_to(Path.cwd()), "keep evidence outside the checkout")
    ensure(1 <= rounds <= 20, "rounds outside 1 to 20")
    ensure(0 <= fallbacks <= 4, "loop fallbacks outside 0 to 4")
    harness = provenance()
    ensure(not harness["dirty"], "commit or stash changes before an evaluation run")
    helpers = runtime.helper_digests()
    ensure(helpers == ROOTFS_HELPERS, "helpers differ from the pinned rootfs")
    verified = VERIFIED_IMAGES.get(PIN["rootfs_sha256"])
    ensure(verified or unverified, "image not verified: requalify it or pass --unverified-image")
    spec, cases = load_set(name)
    token = bench.VERSION.set(spec.get("fixture_version", 2))
    os.umask(0o077)
    private_temp()
    entries = registry(cases)
    out.mkdir(mode=0o700, parents=True)
    attempts = out / "attempts"
    attempts.mkdir(mode=0o700)
    runner = Runner(q.ROOT)
    runner.benchmark_scope = True
    try:
        with runner.lock():
            ensure(not runner.journal.exists(), "pending cleanup")
            image = benchmark_image.build()
            profile = runtime.preflight(
                runner, model, benchmark_image=(benchmark_image.IMAGE, image)
            )
            m = build_manifest(
                spec, entries, profile, image, rounds, cycle, harness, helpers, verified, fallbacks
            )
            store(out / "manifest.json", m)
            (out / "manifest.json").chmod(0o400)
            pin = digest(out / "manifest.json")
            events: list[Record] = []
            store(out / "events.json", events)
            for number in range(1, rounds + 1):
                for key, c in cases.items():
                    tag = f"{key}-{number}"
                    ensure(provenance() == harness, "checkout changed during the run")
                    base = bench.tree(c["base"])
                    config = dict(
                        profile,
                        stage="eval",
                        feature="verify_on_stop",
                        loop_breaker=dict(max_fallbacks=fallbacks),
                        benchmark=pin,
                        fixture=key,
                        fixture_hash=entries[key]["fixture_hash"],
                        commit=entries[key]["commit"],
                        allowed=sorted(base),
                        editable=sorted(c["fix"]),
                    )
                    events.append(dict(kind="start", attempt=tag, manifest=pin))
                    store(out / "events.json", events)
                    r = runtime.one(
                        attempts, tag, runner, model, base, c["task"], config, verifier=grader(c)
                    )
                    events.append(
                        dict(kind="finish", attempt=tag, manifest=pin, status=r["status"])
                    )
                    store(out / "events.json", events)
                    print(tag, r["status"], r.get("stop_class"), r["requests"], flush=True)
    finally:
        bench.VERSION.reset(token)
    report = summarize(out)
    store(out / "summary.json", report)
    return report


# ---------------------------------------------------------------- summary


def attempt_rows(out: Path) -> list[Record]:
    from ..agent import finish_report

    rows = []
    for path in sorted((out / "attempts").glob("*/result.json")):
        r = finish_report(json.loads(path.read_text()))
        codes: Counter[str] = Counter()
        events = path.with_name("events.jsonl")
        if events.exists():
            for line in events.read_text().splitlines():
                e = json.loads(line)
                if e["kind"] == "rejected":
                    codes["rejected:" + e["code"]] += 1
                elif e["kind"] == "outcome" and e.get("error_code"):
                    codes[e["error_code"]] += 1
        breaker = r["loop_breaker"]
        rows.append(
            dict(
                attempt=path.parent.name,
                task=path.parent.name.rsplit("-", 1)[0],
                status=r["status"],
                verified=r["status"] == "verified",
                clean=r["clean"],
                stop_class=r["stop_class"],
                reason=r.get("generation_reason") or r.get("stop_reason"),
                requests=r["requests"],
                requests_after_last_change=r["requests_after_last_change"],
                elapsed_s=round(r.get("elapsed_s") or 0, 2),
                prompt_tokens=(r.get("tokens") or {}).get("prompt") or 0,
                generated_tokens=(r.get("tokens") or {}).get("generated") or 0,
                teardown_complete=bool(r.get("teardown_complete")),
                loop_detected=breaker["detected"],
                loop_mutations=breaker["mutations"],
                loop_fallbacks=len(breaker["fallbacks"]),
                loop_stopped=bool(breaker["stopped"]),
                loop_breaker_used=bool(r["loop_breaker_used"]),
                errors=dict(codes),
            )
        )
    return rows


def rate(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def summarize(out: Path) -> Record:
    m = json.loads((out / "manifest.json").read_text())
    rows = attempt_rows(out)
    expected = len(m["task_set"]["tasks"]) * m["task_set"]["rounds"]
    n = len(rows)
    verified = sum(r["verified"] for r in rows)
    clean = sum(r["clean"] for r in rows)
    errors: Counter[str] = Counter()
    for r in rows:
        errors.update(r["errors"])
    per_task: dict[str, Record] = {}
    for r in rows:
        cell = per_task.setdefault(r["task"], dict(attempts=0, verified=0, clean=0))
        cell["attempts"] += 1
        cell["verified"] += r["verified"]
        cell["clean"] += r["clean"]
    return dict(
        schema=SCHEMA,
        run_id=m["run_id"],
        cycle_id=m["cycle_id"],
        task_set=m["task_set"]["id"],
        tier=m["task_set"]["tier"],
        sealed=m["sealed"],
        complete=n == expected,
        attempts=n,
        expected_attempts=expected,
        verified=verified,
        pass_rate=rate(verified, n),
        clean_verified=clean,
        clean_pass_rate=rate(clean, n),
        final_answers=sum(r["stop_class"] == "final" for r in rows),
        stops=dict(Counter(r["reason"] for r in rows if r["stop_class"] != "final")),
        stop_classes=dict(Counter(r["stop_class"] for r in rows)),
        infrastructure=sum(r["stop_class"] == "infrastructure" for r in rows),
        teardowns_complete=sum(r["teardown_complete"] for r in rows),
        loop_breaker=dict(
            attempts_detected=sum(bool(r["loop_detected"]) for r in rows),
            attempts_mutated=sum(bool(r["loop_mutations"]) for r in rows),
            attempts_with_fallback=sum(r["loop_breaker_used"] for r in rows),
            attempts_stopped=sum(r["loop_stopped"] for r in rows),
            fallback_requests=sum(r["loop_fallbacks"] for r in rows),
        ),
        requests=sum(r["requests"] for r in rows),
        requests_after_last_change=sum(r["requests_after_last_change"] for r in rows),
        prompt_tokens=sum(r["prompt_tokens"] for r in rows),
        generated_tokens=sum(r["generated_tokens"] for r in rows),
        elapsed_s=round(sum(r["elapsed_s"] for r in rows), 1),
        tool_errors=dict(errors),
        per_task=per_task,
    )


def render(s: Record) -> str:
    def pct(value):
        return "n/a" if value is None else f"{100 * value:.1f}%"

    lines = [
        f"{s['run_id']}  set {s['task_set']} ({s['tier']}{', sealed' if s['sealed'] else ''})"
        + ("" if s["complete"] else f"  INCOMPLETE {s['attempts']}/{s['expected_attempts']}"),
        f"pass rate        {s['verified']}/{s['attempts']}  {pct(s['pass_rate'])}",
        f"clean pass rate  {s['clean_verified']}/{s['attempts']}  {pct(s['clean_pass_rate'])}"
        "  (every request at temperature 0)",
        f"final answers    {s['final_answers']}   infrastructure {s['infrastructure']}"
        f"   teardowns {s['teardowns_complete']}/{s['attempts']}",
        "loop breaker     "
        + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in s["loop_breaker"].items()),
        f"requests         {s['requests']}  after last change {s['requests_after_last_change']}",
        f"tokens           prompt {s['prompt_tokens']}  generated {s['generated_tokens']}"
        f"   time {s['elapsed_s']} s",
        "stops            " + (json.dumps(s["stops"], sort_keys=True) if s["stops"] else "none"),
        "tool errors      "
        + (json.dumps(s["tool_errors"], sort_keys=True) if s["tool_errors"] else "none"),
        "per task         "
        + "  ".join(
            f"{k} {v['verified']}/{v['attempts']}" for k, v in sorted(s["per_task"].items())
        ),
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------- compare


def compare(control: Path, candidate: Path) -> Record:
    a = json.loads((control / "manifest.json").read_text())
    b = json.loads((candidate / "manifest.json").read_text())
    cautions = []
    if a["task_set"]["manifest_sha256"] != b["task_set"]["manifest_sha256"]:
        raise RuntimeError("runs use different task sets")
    for label, x, y in (
        ("model", a["model"]["sha256"], b["model"]["sha256"]),
        ("driver", a["model"]["driver_sha256"], b["model"]["driver_sha256"]),
        ("image", a["image"]["rootfs_sha256"], b["image"]["rootfs_sha256"]),
        ("sampling", a["sampling"], b["sampling"]),
        ("date", a["created"][:10], b["created"][:10]),
        ("rounds", a["task_set"]["rounds"], b["task_set"]["rounds"]),
    ):
        if x != y:
            cautions.append(f"{label} differs")
    left = {r["attempt"]: r for r in attempt_rows(control)}
    right = {r["attempt"]: r for r in attempt_rows(candidate)}
    shared = sorted(set(left) & set(right))
    gains = [t for t in shared if right[t]["verified"] and not left[t]["verified"]]
    losses = [t for t in shared if left[t]["verified"] and not right[t]["verified"]]
    sa, sb = summarize(control), summarize(candidate)
    keys = (
        "verified",
        "clean_verified",
        "final_answers",
        "requests",
        "requests_after_last_change",
        "prompt_tokens",
        "elapsed_s",
    )
    return dict(
        control=sa["run_id"],
        candidate=sb["run_id"],
        harness=[a["harness"]["commit"], b["harness"]["commit"]],
        cautions=cautions,
        paired_attempts=len(shared),
        gains=gains,
        losses=losses,
        metrics={k: [sa[k], sb[k]] for k in keys},
        per_task={
            task: [sa["per_task"].get(task, {}).get("verified"), cell["verified"]]
            for task, cell in sorted(sb["per_task"].items())
        },
    )


# ---------------------------------------------------------------- seal


def decision(out: Path) -> Record | None:
    path = out / "decision.json"
    return json.loads(path.read_text()) if path.exists() else None


def decide(verdict: str, runs: list[Path], cycle: str, note: str) -> list[Record]:
    ensure(verdict in ("go", "no-go"), "verdict must be go or no-go")
    records = []
    for out in runs:
        m = json.loads((out / "manifest.json").read_text())
        ensure(decision(out) is None, "decision already recorded")
        ensure(m["cycle_id"] in (None, cycle), "run belongs to another cycle")
        summary = summarize(out)
        ensure(summary["complete"], "run incomplete")
        store(out / "summary.json", summary)
        records.append(
            dict(
                cycle_id=cycle,
                verdict=verdict,
                note=note,
                recorded=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                run_id=m["run_id"],
                harness_commit=m["harness"]["commit"],
                manifest_sha256=digest(out / "manifest.json"),
                summary_sha256=digest(out / "summary.json"),
            )
        )
    for out, record in zip(runs, records):
        store(out / "decision.json", record)
    return records


def transcript(out: Path, attempt: str, width: int = 2000) -> str:
    m = json.loads((out / "manifest.json").read_text())
    if m["sealed"] and decision(out) is None:
        raise PermissionError(
            "sealed run: record the go/no-go with `eval decide` before reading transcripts"
        )
    root = out / "attempts" / attempt
    ensure(root.parent == out / "attempts" and (root / "events.jsonl").exists(), "no such attempt")
    blobs = root / "blobs"
    lines = []
    for line in (root / "events.jsonl").read_text().splitlines():
        e = json.loads(line)
        if e["kind"] == "intent":
            args = (blobs / e["arguments"]).read_text()
            lines.append(f"\n[{e['request']}] {e['tool']} {args[:width]}")
        elif e["kind"] == "outcome":
            row = json.loads((blobs / e["result_sha256"]).read_text())
            lines.append(
                f"   -> {row['status']} {row.get('error_code') or ''} "
                + repr(row.get("content", ""))[:width]
            )
        elif e["kind"] == "rejected":
            lines.append(
                f"\n[{e['request']}] REJECTED {e['code']} "
                + (blobs / e["message"]).read_text()[:width]
            )
        elif e["kind"] in ("termination", "early_check", "hint") or e["kind"].startswith("loop_"):
            lines.append(
                f"{e['kind']} "
                + json.dumps(
                    {
                        k: v
                        for k, v in e.items()
                        if k in ("reason", "generation", "request", "temperature", "seed")
                    }
                )
            )
    return "\n".join(lines)


# ---------------------------------------------------------------- cli


def configure(parser: argparse.ArgumentParser) -> None:
    parser.set_defaults(handler=cli, parser=parser, action="eval")
    sub = parser.add_subparsers(dest="eval_action", required=True)
    r = sub.add_parser("run", help="Run a task set and write a manifest and summary")
    r.add_argument("task_set")
    r.add_argument("directory", type=Path)
    r.add_argument("--rounds", type=int, default=3)
    r.add_argument("--model", type=Path)
    r.add_argument("--cycle")
    r.add_argument("--unverified-image", action="store_true")
    r.add_argument(
        "--loop-fallbacks",
        type=int,
        default=0,
        help="temperature fallbacks allowed per attempt after a repeat (default 0: off)",
    )
    s = sub.add_parser("summary", help="Print pass rate, clean pass rate and run metrics")
    s.add_argument("directory", type=Path)
    s.add_argument("--json", action="store_true")
    c = sub.add_parser("compare", help="Paired comparison of a control and a candidate run")
    c.add_argument("control", type=Path)
    c.add_argument("candidate", type=Path)
    w = sub.add_parser("show", help="Print one attempt's transcript (refused for sealed runs)")
    w.add_argument("directory", type=Path)
    w.add_argument("attempt")
    d = sub.add_parser("decide", help="Record go or no-go and unseal the listed runs")
    d.add_argument("verdict", choices=["go", "no-go"])
    d.add_argument("directories", type=Path, nargs="+")
    d.add_argument("--cycle", required=True)
    d.add_argument("--note", default="")


def cli(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    action = args.eval_action
    try:
        if action == "run":
            models = [args.model] if args.model else list(Path("..").glob("*.gguf"))
            if len(models) != 1 or not models[0].is_file():
                parser.error("Specify a single --model GGUF")
            report = run(
                args.task_set,
                args.directory,
                models[0].resolve(),
                args.rounds,
                args.cycle,
                args.unverified_image,
                args.loop_fallbacks,
            )
            print(render(report))
            return 0 if report["complete"] and not report["infrastructure"] else 1
        if action == "summary":
            report = summarize(args.directory.resolve())
            print(json.dumps(report, indent=1) if args.json else render(report))
            return 0
        if action == "compare":
            print(json.dumps(compare(args.control.resolve(), args.candidate.resolve()), indent=1))
            return 0
        if action == "show":
            print(transcript(args.directory.resolve(), args.attempt))
            return 0
        records = decide(
            args.verdict, [p.resolve() for p in args.directories], args.cycle, args.note
        )
        print(json.dumps(records, indent=1))
        return 0
    except PermissionError as exc:
        print(str(exc))
        return 2
    except (RuntimeError, OSError, ValueError) as exc:
        print("error:", str(exc))
        return 1
