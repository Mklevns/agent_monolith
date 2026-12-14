import argparse
import json
import time
from pathlib import Path

from ..doctor import doctor
from .probes import dry_run
from .sweep import SIZES, bench, sweep

STATUSES = ("pending", "pass", "fail", "blocked")


def save(out, profile):
    temp = out / "profile.tmp"
    temp.write_text(json.dumps(profile, indent=2) + "\n")
    temp.replace(out / "profile.json")


def global_options(p):
    # Retain both argument orders for the original diagnostics.
    p.add_argument("--model", dest="diagnostic_model", type=Path, help=argparse.SUPPRESS)
    p.add_argument("--out", type=Path, help=argparse.SUPPRESS)


def register(commands):
    from . import phase3, phase4, phase5

    suite = commands.add_parser("phase3", help="Run scripted gates and the MVP suite")
    suite.set_defaults(handler=phase3.cli, parser=suite, action="phase3")
    suite.add_argument("--model", type=Path)
    suite.add_argument("--json", action="store_true")
    suite.add_argument("--self-test", action="store_true")
    phase4.configure(commands.add_parser("phase4", help="Plan, qualify, run or audit a benchmark"))
    phase5.configure(
        commands.add_parser("phase5", help="Plan, qualify, run or audit paired experiments")
    )
    from . import evals

    evals.configure(commands.add_parser("eval", help="Run, summarize or compare a task set"))
    for name, summary in (
        ("doctor", "Record host, model and GPU diagnostics"),
        ("cpu", "Run CPU inference probes"),
        ("gpu", "Sweep GPU context sizes"),
        ("live", "Probe an existing loopback HTTP server"),
        ("phase1", "Check offline sandbox isolation"),
        ("phase2", "Exercise tool contracts and model probes"),
    ):
        sub = commands.add_parser(name, help=summary)
        sub.set_defaults(action=name)
        if name != "phase1":
            sub.add_argument("--model", type=Path, default=argparse.SUPPRESS)
            sub.add_argument("--out", type=Path, default=argparse.SUPPRESS)


def dispatch(a, p):
    if hasattr(a, "handler"):
        if a.out or a.diagnostic_model:
            p.error("place command options after the command")
        return a.handler(a, a.parser)
    a.model = getattr(a, "model", a.diagnostic_model)
    if a.action == "phase1":
        from .phase1 import main as run_phase1

        if a.model or a.out:
            p.error("phase1 uses fixed fixtures and an automatic evidence directory")
        return run_phase1()
    models = [a.model] if a.model else list(Path(".").glob("*.gguf"))
    if len(models) != 1 or not models[0].is_file():
        p.error("Specify a single --model GGUF")
    if a.action == "phase2":
        from .phase2 import main as run_phase2

        return run_phase2(models[0], a.out or Path("evidence/M2") / str(time.time_ns()))
    out = a.out or Path("evidence/M0") / (a.action + "-" + str(time.time_ns()))
    out.mkdir(parents=True, mode=0o700, exist_ok=False)
    print(out, flush=True)
    if a.action == "live":
        from .live import check

        return check(out, models[0])
    profile = doctor(models[0])
    profile.update(
        action=a.action,
        status="pending",
        selected_ctx=None,
        transport="in-process llama-server handlers",
        tool_executions=0,
        requested_contexts=list(SIZES),
        status_vocabulary=STATUSES,
    )
    save(out, profile)
    try:
        (out / "scripted.json").write_text(json.dumps(dry_run(), indent=2))
        profile["scripted_cases"] = 5
        if a.action == "doctor":
            profile["status"] = "pass" if profile["gpu_MiB"] else "blocked"
        elif a.action == "cpu":
            r = bench(out, models[0], 16384, False)
            profile["cpu"] = r
            profile["status"] = (
                "pass"
                if r["passed_cases"] == list(range(5))
                and r["counts_match"]
                and r["same"]["cold"]
                and r["edit"]["cold"]
                else "fail"
            )
        elif set(profile["gpu_MiB"]) != {"0", "1"}:
            profile.update(
                status="blocked", reason="Need two GPUs with readable nvidia-smi telemetry"
            )
        else:
            results = sweep(out, models[0])
            profile["sweep"] = results
            profile["selected_ctx"] = max(
                (n for n, r in results.items() if r["pass"]), default=None
            )
            profile["status"] = "pass" if profile["selected_ctx"] else "fail"
    except Exception as e:
        profile.update(status="fail", error=str(e))
        raise
    finally:
        save(out, profile)
    print(
        json.dumps(
            {
                "status": profile["status"],
                "selected_ctx": profile["selected_ctx"],
                "profile": str(out / "profile.json"),
            }
        )
    )
    return {"pass": 0, "blocked": 2, "fail": 1}[profile["status"]]
