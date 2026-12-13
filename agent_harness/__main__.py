import argparse
import json
import sys
import time
from pathlib import Path

from .doctor import doctor
from .probes import dry_run
from .sweep import bench, sweep, SIZES

STATUSES = ("pending", "pass", "fail", "blocked")


def save(out, profile):
    temp = out/"profile.tmp"
    temp.write_text(json.dumps(profile, indent=2)+"\n")
    temp.replace(out/"profile.json")


def main():
    if sys.argv[1:2]==["phase5"]:
        from .phase5 import main as phase5
        return phase5(sys.argv[2:])
    if sys.argv[1:2]==["phase4"]:
        from .phase4 import main as phase4
        return phase4(sys.argv[2:])
    if sys.argv[1:2] and sys.argv[1] in ("phase3", "run", "recover"):
        from .phase3 import main as phase3
        return phase3(sys.argv[1:])
    p = argparse.ArgumentParser(description="Diagnostics and agent commands: phase3, run, recover. Run from the project root.")
    p.add_argument("action", choices=["doctor","cpu","gpu","live","phase1","phase2"])
    p.add_argument("--model", type=Path)
    p.add_argument("--out", type=Path)
    a = p.parse_args()
    if a.action == "phase1":
        from .phase1 import main as run_phase1
        if a.model or a.out:
            p.error('phase1 uses fixed fixtures and an automatic evidence directory')
        return run_phase1()
    models = [a.model] if a.model else list(Path(".").glob("*.gguf"))
    if len(models) != 1 or not models[0].is_file():
        p.error("Specify a single --model GGUF")
    if a.action == "phase2":
        from .phase2 import main as run_phase2
        return run_phase2(models[0],a.out or Path("evidence/M2")/str(time.time_ns()))
    out = a.out or Path("evidence/M0")/(a.action+"-"+str(time.time_ns()))
    out.mkdir(parents=True, mode=0o700, exist_ok=False)
    print(out, flush=True)
    if a.action == "live":
        from .live import check
        return check(out, models[0])
    profile = doctor(models[0])
    profile.update(action=a.action, status="pending", selected_ctx=None,
                   transport="in-process llama-server handlers", tool_executions=0,
                   requested_contexts=list(SIZES), status_vocabulary=STATUSES)
    save(out,profile)
    try:
        (out/"scripted.json").write_text(json.dumps(dry_run(), indent=2))
        profile["scripted_cases"] = 5
        if a.action == "doctor":
            profile["status"] = "pass" if len(profile["gpu_MiB"]) == 2 else "blocked"
        elif a.action == "cpu":
            r = bench(out, models[0], 16384, False)
            profile["cpu"] = r
            profile["status"] = ("pass" if r["passed_cases"] == list(range(5))
                                 and r["counts_match"] and r["same"]["cold"]
                                 and r["edit"]["cold"] else "fail")
        elif set(profile["gpu_MiB"]) != {"0","1"}:
            profile.update(status="blocked", reason="Need two GPUs with readable nvidia-smi telemetry")
        else:
            results = sweep(out,models[0])
            profile["sweep"] = results
            profile["selected_ctx"] = max((n for n,r in results.items() if r["pass"]),default=None)
            profile["status"] = "pass" if profile["selected_ctx"] else "fail"
    except Exception as e:
        profile.update(status="fail", error=str(e))
        raise
    finally:
        save(out, profile)
    print(json.dumps({"status":profile["status"], "selected_ctx":profile["selected_ctx"],
                      "profile":str(out/"profile.json")}))
    return {"pass":0,"blocked":2,"fail":1}[profile["status"]]


if __name__ == "__main__":
    sys.exit(main())
