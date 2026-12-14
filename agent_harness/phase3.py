"""CLI and reproducible single-slot MVP suite. No network or host command fallback."""
import argparse
from contextlib import contextmanager
import json
import re
from pathlib import Path
import subprocess
import sys
import time

from .agent import (EXITS, CTX, SECONDS, MAX_REQUESTS, MARGIN, GENERATE, RESULT,
                    Deadline, attempt, report_for, wall_timer)
from .doctor import digest, gpu_memory
from .driver import launch, flags_for
from .fixtures import CASES, fixtures, ensure
from .image import build
from .journal import encoded, recover, sha, store
from .probes import SYSTEM, user, request
from .sandbox import Runner
from .schema import TOOLS, VERSION
from .snapshot import snapshot, path_ok, manifest

ORDER=("P1","R1")*3
TASKS={
    "P1":"Fix page.py so page(items, index, size) returns the correct zero-based page, including partial and empty pages. Preserve the API. Only page.py is editable.",
    "R1":"Fix first.rs so first safely handles empty slices and returns the first element when present. Preserve the public API. Only first.rs is editable.",
}
PIN={
    "rootfs_sha256":"2fa0b9f28d81e091c3d5fc5ad048748e078192ff4b7d39024d79f2b9caa60a77",
    "model_sha256":"a90f21c70921458da108357979c21fbd076e5064de3e162476c308f379005424",
    "template_sha256":"32bf2564d2245b98298677d3ac2332ab50bc3279740c13c3974689464b38aa3c",
    "schema_sha256":"207a4c6a8ec533eea1c1d01a65fcd185aebce383bd60f05cd33b43e7dc30a0ff",
}


def source_hash():
    files=sorted(Path("agent_harness").glob("*.py"))+[Path("routes.cpp"),Path("build.sh")]
    return sha(encoded({str(p):digest(p) for p in files}))


def file_identity(path):
    st=path.stat()
    return [st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns]


def preflight(runner,model,*,benchmark_image=None):
    schema=(json.dumps(TOOLS,ensure_ascii=True,separators=(",",":"))+"\n").encode()
    ensure(sha(schema)==PIN["schema_sha256"],"Phase 2 schema mismatch")
    archive=runner.state/"phase2.tar"
    if not archive.exists():
        build(archive)
    ensure(digest(archive)==PIN["rootfs_sha256"],"rootfs differs from validated Phase 2 image")
    if benchmark_image is not None:
        archive,expected=benchmark_image
        ensure(digest(archive)==expected,"M4 archive mismatch")
    image=runner.prepare(archive)
    devices=gpu_memory()
    ensure(set(devices)=={"0","1"},"two visible GPUs required")
    ensure(all(v["free"]>=13200 for v in devices.values()),"release existing GPU model before running the suite")
    identity=file_identity(model)
    ensure(digest(model)==PIN["model_sha256"] and identity==file_identity(model),"unexpected GGUF")
    return dict(**PIN,model_identity=identity,source_revision=source_hash(),driver_sha256=digest(Path("routes")),
                image_id=image,system_sha256=sha(SYSTEM.encode()),schema_version=VERSION,
                build="b13237-e985837fb",context=CTX,slots=1,seed=42,temperature=0,cache="fresh process per attempt",
                max_requests=MAX_REQUESTS,seconds=SECONDS,generate=GENERATE,margin=MARGIN,
                result_reserve=RESULT,model=model.name,flags=flags_for(model,CTX,True)[1:])


@contextmanager
def fresh_model(root,tag,model,deadline,profile):
    ensure(source_hash()==profile["source_revision"] and digest(Path("routes"))==profile["driver_sha256"],
           "harness changed during suite")
    ensure(file_identity(model)==profile["model_identity"],"model changed during suite")
    before=gpu_memory()
    with launch(root,tag,model,CTX,True) as driver:
        with wall_timer(deadline-time.monotonic()):
            props=driver("props",{})
            ensure(driver.flags==profile["flags"],"launch flags changed")
            ensure(props["total_slots"]==1 and props["default_generation_settings"]["n_ctx"]==CTX,
                   "wrong slot configuration")
            ensure(sha(props["chat_template"].encode())==profile["template_sha256"],"wrong chat template")
            ensure(profile["build"]==props.get("build_info"),"wrong llama.cpp build")
            ensure(Path(props["model_path"]).resolve()==model.resolve(),"wrong loaded model")
            empty=driver("count",request([user("")],GENERATE))["input_tokens"]
            ensure(empty==734,"fixed prompt or schema overhead drift")
            after=gpu_memory()
            ensure(all(after[i]["used"]-before[i]["used"]>1024 and after[i]["free"]>=1024
                       for i in ("0","1")),"GPU split or headroom check failed")
        yield driver
    log=(root/(tag+".log")).read_text(errors="replace")
    ensure(not re.search(r"truncated = 1|out of memory|context shift -",log,re.I),
           "possible truncation, OOM or context shift")


def one(root,tag,runner,model,base,task,config,**options):
    config=dict(config,initial=manifest(base),require_teardown=True)
    out=root/tag
    start=time.monotonic()
    deadline=start+SECONDS
    r=report_for(out)
    try:
        with fresh_model(root,tag,model,deadline,config) as driver:
            loaded=time.monotonic()-start
            r=attempt(out,runner,driver,base,task,config,deadline=deadline,**options)
            r["timing_s"]["model_load"]=loaded
    except (KeyboardInterrupt,Deadline,Exception) as exc:
        status="infrastructure_error"
        if isinstance(exc,KeyboardInterrupt):
            status="interrupted"
        if isinstance(exc,Deadline):
            status="budget_exhausted"
        if (out/"events.jsonl").exists():
            try:
                saved=recover(out)
                if saved["status"]=="unknown_execution_state":
                    status=saved["status"]
                r.update(saved)
            except Exception:
                status="infrastructure_error"
        r.update(status=status,stop_reason=f"{type(exc).__name__}: {str(exc)[:400]}")
    out.mkdir(exist_ok=True,mode=0o700)
    if runner.journal.exists() and r["status"]!="unknown_execution_state":
        r.update(status="infrastructure_error",stop_reason="sandbox cleanup not confirmed")
    if r["status"]=="verified" and time.monotonic()>=deadline:
        r.update(status="budget_exhausted",stop_reason="deadline during teardown")
    r["elapsed_s"]=time.monotonic()-start
    r["config_hash"]=sha(encoded(config))
    r["teardown_complete"]=not runner.journal.exists()
    store(out/"result.json",r)
    return r


def production_profile(runner, profile):
    """Select the qualified treatment only at production and smoke entry points."""
    # Only a completed, discarded shell snapshot can enter the scope-stop path.
    # Unconfirmed tool calls and failed cleanup still block verification.
    runner.benchmark_scope = True
    return dict(profile, stage="5B", feature="verify_on_stop")


def batch(root,runner,model,manifest,controls):
    manifest = production_profile(runner, manifest)
    store(root/"baseline.json",manifest)
    attempts=[]
    config_hash=sha(encoded(manifest))
    for index,key in enumerate(ORDER):
        tag=f"{key}-{index//2+1}"
        name,src=CASES[key][:2]
        config=dict(manifest,fixture=key,commit=controls[key]["commit"],allowed=[name],editable=[name])
        print(f"[{index+1}/6] {tag}",file=sys.stderr,flush=True)
        r=one(root,tag,runner,model,{name:[False,src]},TASKS[key],config)
        r.update(fixture=key,attempt=index//2+1,baseline_hash=config_hash)
        # Keep free-form responses and check output in the private attempt directory.
        attempts.append({k:v for k,v in r.items() if k not in ("answer","verification")})
        print(tag,r["status"],r["stop_reason"],file=sys.stderr,flush=True)
        store(root/"progress.json",attempts)
        if r["status"] in ("interrupted","unknown_execution_state") or runner.journal.exists():
            break
    wins={key:sum(a["fixture"]==key and a["status"]=="verified" for a in attempts) for key in TASKS}
    ok=len(attempts)==6 and min(wins.values())>0
    status="verified" if ok else "failed_checks"
    for failure in ("infrastructure_error","interrupted","unknown_execution_state"):
        if any(a["status"]==failure for a in attempts):
            status=failure
    return dict(status=status,run_id=root.name,baseline_hash=config_hash,attempts=attempts,
                verified_by_task=wins,verified_total=sum(wins.values()),evidence_dir=str(root),
                stop_reason="suite completed" if len(attempts)==6 else "suite halted for safety",
                **{"M3-04":"pass" if status=="verified" else "fail"})


def gates(root):
    with (root/"tests.log").open("w") as log:
        p=subprocess.run([sys.executable,"-m","unittest","discover","-s","tests","-v"],
                         stdout=log,stderr=subprocess.STDOUT,timeout=180)
    output=(root/"tests.log").read_text()
    required=("test_malformed","test_crash_after_write","test_intent_io_failure","test_torn_and_corrupt",
              "test_strikes_and_reset","test_global_limit","test_clock","test_context_and_mismatch",
              "test_false_claim_and_patch_integrity","test_cli_statuses","test_graded_batch_with_scripted_driver",
              "test_production_stop","test_production_no_check","test_smoke_safe_stop")
    passed={line.split()[0] for line in output.splitlines()
            if "(test_phase3.Gates." in line and line.endswith(" ... ok")}
    ensure(p.returncode==0 and set(required)<=passed,"scripted tests failed or missing; see tests.log")
    return {f"M3-0{i}":"pass" for i in (1,2,3)}


def execute(args,root):
    if args.action=="recover":
        target=Path(args.directory).resolve()
        return {**report_for(target),**recover(target)}
    ensure(Path.cwd()==Path(__file__).resolve().parents[1],"run from the trusted harness directory")
    if args.action=="run":
        ensure(not Path.cwd().is_relative_to(args.repo.resolve()),"use a separate source checkout")
        ensure(args.task.strip() and (args.check is None or args.check.strip()),"empty task or check")
    root.mkdir(mode=0o700,parents=True,exist_ok=False)
    print("Evidence",root,file=sys.stderr,flush=True)
    suite=args.action=="phase3"
    revision=source_hash()
    results=gates(root) if suite else {}
    if suite:
        results.update(source_revision=revision,command=sys.argv,tests_log=str(root/"tests.log"))
        store(root/"gates.json",results)
        if args.self_test:
            return dict(**results,status="pass",stop_reason="scripted gates only; no live trials",
                        evidence_dir=str(root),attempts=[])
    models=[args.model] if args.model else list(Path(".").glob("*.gguf"))
    ensure(len(models)==1 and models[0].is_file(),"select a single GGUF with --model")
    model=models[0].resolve()
    runner=Runner(Path(".m1-cache"))
    with runner.lock():
        profile=preflight(runner,model)
        ensure(profile["source_revision"]==revision,"source changed since startup")
        if suite:
            controls=fixtures(root,runner)
            store(root/"controls.json",controls)
            profile.update(order=ORDER,tasks=TASKS,commits={k:v["commit"] for k,v in controls.items()})
            return {**results,**batch(root,runner,model,profile,controls)}
        inputs=set(args.file or [])|set(args.read_only or [])
        added=set(args.create or [])
        ensure(not (set(args.file or []) & set(args.read_only or []) or inputs & added),"overlapping file lists")
        for dest in added:
            path_ok(dest)
            ensure(not (args.repo/dest).exists(),"create path already exists")
        base=snapshot(args.repo,args.commit,inputs)
        config=dict(production_profile(runner, profile),allowed=sorted(inputs|added),editable=sorted(set(args.file or [])|added),
                    check=args.check,commit=args.commit)
        return one(root,"attempt",runner,model,base,args.task,config)


def emit(report,machine):
    if machine:
        print(json.dumps(report,ensure_ascii=True,allow_nan=False))
    else:
        print(report["status"],ascii(report["stop_reason"]))
        if "verified_by_task" in report:
            for key,count in report["verified_by_task"].items():
                print(key,f"{count}/3 verified")
            print("Total",f"{report['verified_total']}/6 verified")
        if report.get("changed_paths"):
            print("Changed",", ".join(report["changed_paths"]))
        if report.get("patch_path"):
            print("Patch",ascii(report["patch_path"]),report["patch_sha256"])
        if report.get("verification"):
            print("Check",json.dumps(report["verification"],ensure_ascii=True))
        if report.get("answer"):
            print("Agent",json.dumps(report["answer"],ensure_ascii=True))
        if "requests" in report:
            print("Requests",report["requests"],"Elapsed",round(report["elapsed_s"],2),"s")
        print("Evidence",ascii(report["evidence_dir"]))
    return 0 if report["status"]=="pass" else EXITS[report["status"]]


def main(argv):
    p=argparse.ArgumentParser(prog="python3 -m agent_harness "+argv[0])
    configure(p,argv[0])
    return cli(p.parse_args(argv[1:]),p)


def configure(p,action):
    p.set_defaults(handler=cli,parser=p)
    p.set_defaults(action=action)
    p.add_argument("--json",action="store_true")
    if action=="recover":
        p.add_argument("directory")
    else:
        p.add_argument("--model",type=Path)
        if action=="phase3":
            p.add_argument("--self-test",action="store_true")
        else:
            p.description="Select at least one tracked input with --file or --read-only."
            p.add_argument("--repo",type=Path,required=True)
            p.add_argument("--commit",required=True,help="full 40-hex SHA of HEAD")
            p.add_argument("--task",required=True)
            for flag in ("file","create","read-only"):
                p.add_argument("--"+flag,action="append",metavar="PATH",help={
                    "file":"editable tracked input (repeatable)",
                    "read-only":"protected tracked input (repeatable)",
                    "create":"allowed new file (repeatable)"}[flag])
            p.add_argument("--check",help="operator-selected shell check in a fresh sandbox")


def cli(args,p):
    if args.action=="run" and not (args.file or args.read_only):
        p.error("provide at least one existing input with --file or --read-only")
    root=Path("evidence/M3")/str(time.time_ns())
    try:
        report=execute(args,root)
    except (Exception,KeyboardInterrupt) as exc:
        report=report_for(root)
        report.update(stop_reason=f"{type(exc).__name__}: {str(exc)[:700]}")
        if isinstance(exc,KeyboardInterrupt):
            report["status"]="interrupted"
        if (root/"gates.json").exists():
            progress=root/"progress.json"
            attempts=json.loads(progress.read_text()) if progress.exists() else []
            report.update(json.loads((root/"gates.json").read_text()),attempts=attempts,**{"M3-04":"blocked"})
    if root.exists():
        store(root/"summary.json",report)
    return emit(report,args.json)
