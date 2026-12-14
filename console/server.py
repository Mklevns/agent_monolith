"""Local, single-user Monolith console. Keep this adapter outside the model loop."""
import argparse
import hashlib
import json
import os
import re
import secrets
import shlex
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

HERE = Path(__file__).resolve().parent
STATE = Path.home()/".local/state/agent-monolith"
MCP = Path.home()/".gemini/config/mcp_config.json"
TOKEN = secrets.token_hex(32)
PORT = 8787
ORIGIN = f"http://127.0.0.1:{PORT}"
LOCK = threading.Lock()
GPU_LOCK = threading.Lock()
GPU_TTL_S = 3.0
GPU_CACHE = None
SUMMARY_LOCK = threading.Lock()
SUMMARY_CACHE = {}
active = None


SKIP_PARTS = {"target", "build", "dist", "__pycache__", ".pytest_cache", ".agent_notes.md"}
BLOCK_PARTS = {
    ".git", ".gitattributes", ".gitmodules", ".gitconfig", ".ssh", ".aws",
    ".netrc", ".gnupg", ".cargo", ".env", "credentials", "id_rsa", "id_ed25519",
}


def read(path, default=None):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        with tmp.open("w", encoding="utf-8") as stream:
            stream.write(json.dumps(data))
            stream.flush()
            os.fsync(stream.fileno())
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def run_sort_key(path):
    stem = path.stem.removeprefix("run-")
    return (1, int(stem), path.name) if stem.isdigit() else (0, 0, path.name)


def git(repo, *args):
    output = subprocess.check_output(["/usr/bin/git", "-C", repo, "-c", "core.fsmonitor=false",
                                    "-c", "core.hooksPath=/dev/null", *args],
                                   stderr=subprocess.DEVNULL, timeout=12).decode()
    return output if "-rz" in args else output.strip()


def command():
    return {"command": "/usr/bin/python3", "args": ["-I", str(HERE/"bridge.py")]}


def configured():
    return (read(MCP,{}) or {}).get("mcpServers",{}).get("monolith") == command()


def title_for(task):
    lines = str(task or "").strip().splitlines()
    if not lines:
        return "Untitled run"
    first = re.split(r"[.!?](?:\s|$)", lines[0], maxsplit=1)[0].strip()
    if not first:
        return "Untitled run"
    return first if len(first)<=56 else first[:55].rsplit(" ",1)[0]+"…"


def history():
    recent = [read(p) for p in sorted(STATE.glob("run-*.json"),key=run_sort_key,reverse=True)]
    return [dict(entry,title=title_for(entry.get("task",""))) for entry in recent if entry]+cfg["history"]


def detail(item):
    path = Path(item["path"])
    r = read(path/"result.json",{})
    manifest = read(path/"manifest.json",{})
    config = manifest.get("config",{})
    events = []
    if (path/"events.jsonl").exists():
        for line in (path/"events.jsonl").read_text(errors="replace").splitlines():
            try:
                events.append(json.loads(line))
            except ValueError:
                break
    requests = [e for e in events if e["kind"]=="request"]
    status = item.get("status",r.get("status","unknown"))
    elapsed = r.get("elapsed_s",0)
    current=active
    if status=="running":
        if current and current["id"]==item["id"]:
            elapsed = time.time()-item["started"]
        else:
            status="interrupted"
    data = dict(id=item["id"],title=item["title"],repo=item["repo"],status=status,
                started=item["started"],commit=config.get("commit",item.get("commit","")),
                elapsed=elapsed, requests=len(requests), context=[x["input_tokens"] for x in requests],
                generated=r.get("tokens",{}).get("generated",0), task=manifest.get("task",item.get("task","")),
                reason=r.get("stop_reason",item.get("reason","")),answer=r.get("answer"),
                events=events, check=config.get("check",item.get("check","")),
                verification=r.get("verification"), teardown=r.get("teardown_complete"),
                files=[n for n in config.get("editable",item.get("files",[])) if n not in item.get("create",[])],
                create=item.get("create",[]),
                readonly=sorted(set(config["allowed"])-set(config.get("editable",[]))) if "allowed" in config else item.get("readonly",[]),
                patch="", digest=r.get("patch_sha256"), early=r.get("early_check",False))
    if data["digest"]:
        patch = path/"changes.patch"
        if patch.is_file() and not patch.is_symlink():
            raw = patch.read_bytes()
            if hashlib.sha256(raw).hexdigest()==data["digest"]:
                data["patch"]=raw.decode()
        if not data["patch"]:
            data.update(status="integrity_error",reason="Patch missing or hash mismatch")
    data["runtime"] = item.get("runtime", {})
    data["max_requests"] = config.get("max_requests", data["runtime"].get("max_requests",30))
    data["ctx"] = config.get("context", data["runtime"].get("ctx",32768))
    repo = cfg["repos"].get(item["repo"])
    if data["patch"] and repo and data["status"] in ("verified","unverified"):
        data["apply_command"] = shlex.join(["agent-harness","apply",str(path.resolve()),
            "--repo",str(Path(repo).resolve()),"--check"])
    return data


def gpu():
    global GPU_CACHE
    with GPU_LOCK:
        if GPU_CACHE is None or time.monotonic() - GPU_CACHE[0] >= GPU_TTL_S:
            rows = query_gpu()
            GPU_CACHE = time.monotonic(), rows
        return GPU_CACHE[1]


def query_gpu():
    try:
        output = subprocess.check_output(["nvidia-smi","--query-gpu=index,name,memory.used,memory.total,utilization.gpu",
                                          "--format=csv,noheader,nounits"],timeout=3,text=True)
        return [line.split(", ") for line in output.splitlines()]
    except (OSError,subprocess.SubprocessError):
        return []


def stat_sig(path):
    try:
        st = path.stat()
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


def summary_row(item, current):
    status = item.get("status") or read(Path(item["path"])/"result.json", {}).get("status", "unknown")
    if status == "running" and (not current or current["id"] != item["id"]):
        status = "interrupted"
    return {**{k:item[k] for k in ("id","started","repo","title")}, "status":status}


def recent_rows(current):
    with SUMMARY_LOCK:
        paths = sorted(STATE.glob("run-*.json"), key=run_sort_key, reverse=True)
        for deleted in SUMMARY_CACHE.keys() - set(paths):
            del SUMMARY_CACHE[deleted]
        rows = []
        for path in paths:
            sig = stat_sig(path)
            cached = SUMMARY_CACHE.get(path)
            if cached:
                previous, result, result_sig, row = cached
                if sig == previous and stat_sig(result) == result_sig and (
                    not current or current["id"] != row["id"]
                ):
                    rows.append(row)
                    continue
                del SUMMARY_CACHE[path]
            item = read(path)
            if not item:
                continue
            result = Path(item["path"]) / "result.json"
            result_sig = stat_sig(result)
            item["title"] = title_for(item.get("task", ""))
            row = summary_row(item, current)
            rows.append(row)
            if sig and item.get("status") != "running" and row["status"] not in (
                "running", "interrupted", "unknown"
            ) and (not current or current["id"] != row["id"]):
                SUMMARY_CACHE[path] = sig, result, result_sig, row
        return rows


FILE_LOCK = threading.Lock()
FILE_CACHE = {}
BUDGETS = {
    "ctx": (4096, 131072, 32768),
    "max_requests": (1, 200, 30),
    "timeout": (30, 7200, 1200),
    "max_tokens": (256, 8192, 2048),
    "threads": (1, 128, 8),
}


def runtime_options(payload):
    endpoint = cfg.get("endpoint")
    if endpoint is not None:
        match = re.fullmatch(r"http://(?:127\.0\.0\.1|localhost|\[::1\])(?::([0-9]{1,5}))?/?", endpoint)
        if not match or not 1 <= int(match[1] or 80) <= 65535 or cfg.get("routes") or cfg.get("gpus"):
            raise ValueError("Choose a loopback endpoint or a local driver")
    values = {}
    for key, (low, high, default) in BUDGETS.items():
        value = payload.get(key, cfg.get(key, default))
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"{key} must be an integer from {low} to {high}")
        values[key] = value
    if values["ctx"] <= values["max_tokens"] + 2224:
        raise ValueError("Increase context or reduce the generation limit")
    if endpoint and values["threads"] != 8:
        raise ValueError("Set threads on the inference server")
    return dict(values, endpoint=endpoint, gpus=cfg.get("gpus"), routes=cfg.get("routes"))


def tracked_files(name):
    repo = cfg["repos"][name]
    head = git(repo, "rev-parse", "--verify", "HEAD")
    if not re.fullmatch("[0-9a-f]{40}", head):
        raise ValueError("Invalid HEAD")
    with FILE_LOCK:
        cached = FILE_CACHE.get(repo)
        if cached and cached[0] == head:
            return cached[1]
        paths = []
        for path in git(repo, "ls-tree", "-rz", "--name-only", head).split("\0"):
            try:
                validate_files([path])
            except ValueError:
                continue
            paths.append(path)
        paths.sort()
        FILE_CACHE[repo] = head, paths
        return paths


def campaigns():
    """Read-only progress of registered benchmark campaigns (events.json start/finish pairs)."""
    rows = []
    for name, c in cfg.get("campaigns", {}).items():
        root = Path(c["dir"])
        events = read(root/"events.json", [])
        events = events if isinstance(events, list) else []
        done = sum(1 for e in events if isinstance(e, dict) and e.get("kind") == "finish")
        last = events[-1] if events and isinstance(events[-1], dict) else {}
        current = {k: last.get(k) for k in ("order", "pair", "arm", "shape")} if last.get("kind") == "start" else None
        rows.append(dict(name=name, done=done, total=int(c["total"]), current=current,
                         paused=(root/"PAUSE").exists(), found=(root/"events.json").exists()))
    return rows


def summary():
    current = active
    entries = recent_rows(current)
    entries.extend(summary_row(item, current) for item in cfg["history"])
    draft=read(STATE/"draft.json")
    defaults = runtime_options({})
    return dict(defaults=defaults, runtime=current.get("runtime",defaults) if current else defaults, runs=entries,repos=list(cfg["repos"]),active=current["id"] if current else None,
                model=Path(cfg.get("model") or "Server selected").name,gpus=gpu(),configured=configured(),
                bridge=read(STATE/"bridge.json"),draft=draft,campaigns=campaigns(),csrf=TOKEN)


def finish(proc,item):
    global active
    try:
        output,_=proc.communicate()
        report=json.loads(output)
        root=Path(cfg["root"])
        path=(root/report["evidence_dir"]).resolve()
        if not path.is_relative_to((root/"evidence/M3").resolve()):
            raise ValueError("Unexpected evidence path")
        item.update(path=str(path),status=report["status"],reason=report["stop_reason"])
    except Exception as exc:
        item.update(status="infrastructure_error",reason=f"CLI exited {proc.returncode}. {exc}")
    finally:
        with LOCK:
            save(STATE/("run-"+item["id"]+".json"),item)
            active=None


def validate_files(names):
    if not isinstance(names,list) or len(names)>512:
        raise ValueError("Invalid file list")
    for name in names:
        if not isinstance(name,str) or len(name)>240 or len(name.split("/"))>16:
            raise ValueError("Use approved relative paths without ./ or ../")
        for part in name.split("/"):
            low = part.lower()
            if (not re.fullmatch(r"[A-Za-z0-9_.-]+", part) or part in (".","..")
                    or low in BLOCK_PARTS or part in SKIP_PARTS
                    or low.startswith(".env.") or low.endswith((".key",".pem",".log",".gguf"))):
                raise ValueError("Use approved relative paths without ./ or ../")
    return names


def start(payload):
    global active
    if not isinstance(payload, dict):
        raise ValueError("Invalid request payload")
    name=payload.get("repo")
    if name not in cfg["repos"]:
        raise ValueError("Choose a registered repository")
    repo=Path(cfg["repos"][name])
    task=payload["task"].strip()
    check=payload["check"].strip()
    files=validate_files(payload["files"])
    other=validate_files(payload["readonly"])
    created=validate_files(payload["create"])
    paths=files+other+created
    if (not task or not (files or other) or not (files or created)
            or len(set(paths))!=len(paths) or len(paths)>512):
        raise ValueError("Provide a task and unique file paths, including an existing tracked input and an editable or new file")
    runtime = runtime_options(payload)
    share = payload.get("share_check", False)
    if type(share) is not bool or (share and not check):
        raise ValueError("Sharing requires a verification command")
    key=str(time.time_ns())
    with LOCK:
        if active:
            raise ValueError("The single slot is occupied")
        active=dict(id=key,proc=None,runtime=runtime)
    launched=False
    try:
        commit=git(repo,"rev-parse","HEAD")
        if git(repo,"status","--porcelain","--untracked-files=all"):
            raise ValueError("Dirty repository. Use a clean checkout.")
        if any(not (repo/f).is_file() for f in files+other) or any((repo/f).exists() for f in created):
            raise ValueError("Check file paths against the selected checkout")
        args=[sys.executable,"-B","-m","agent_harness","run","--json","--verbose",
              "--repo",str(repo),"--commit",commit,"--task="+task]
        for opt in ("routes","gpus","pins","model","endpoint"):
            if cfg.get(opt):
                args.append(f"--{opt}={cfg[opt]}")
        for key_name in BUDGETS:
            if runtime["endpoint"] and key_name == "threads":
                continue
            args.append("--"+key_name.replace("_","-")+"="+str(runtime[key_name]))
        if share:
            args.append("--share-check")
        for flag,group in [("--file",files),("--read-only",other),("--create",created)]:
            args.extend(flag+"="+f for f in group)
        if check:
            args.append("--check="+check)
        item=dict(id=key,title=title_for(task),started=time.time(),task=task,repo=name,
                  runtime=runtime,readonly=other,commit=commit,files=files,create=created,check=check,status="running",path=str(STATE/key))
        proc=subprocess.Popen(args,cwd=cfg["root"],stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                              text=True,start_new_session=True,env=dict(os.environ,TMPDIR=str(STATE/"tmp")))
        with LOCK:
            active["proc"]=proc
        try:
            first=proc.stderr.readline().strip()
            match=re.fullmatch(r"Evidence evidence/M3/(\d+)",first)
            if match:
                item["path"]=str(Path(cfg["root"])/"evidence/M3"/match[1]/"attempt")
            save(STATE/("run-"+key+".json"),item)
        finally:
            launched=True
            threading.Thread(target=finish,args=(proc,item),daemon=True).start()
        return {"id":key}
    finally:
        if not launched:
            with LOCK:
                if active and active["id"]==key:
                    active=None


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def reply(self,data,status=200,kind="application/json"):
        raw=data if isinstance(data,bytes) else json.dumps(data).encode()
        self.send_response(status)
        for k,v in {"Content-Type":kind,"Content-Length":str(len(raw)),"Cache-Control":"no-store",
                    "Content-Security-Policy":"default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'none'",
                    "Cross-Origin-Resource-Policy":"same-origin","X-Content-Type-Options":"nosniff",
                    "Referrer-Policy":"no-referrer"}.items():
            self.send_header(k,v)
        self.end_headers()
        self.wfile.write(raw)

    def valid(self):
        return self.headers.get("Host")==ORIGIN.split("//")[1] and self.headers.get("Sec-Fetch-Site","none") in ("none","same-origin")

    def do_GET(self):
        if not self.valid() and not (self.path=="/" and self.headers.get("Host")==ORIGIN.split("//")[1]):
            return self.reply({},403)
        assets={"/":("index.html","text/html; charset=utf-8"),"/app.js":("app.js","text/javascript"),"/style.css":("style.css","text/css")}
        if self.path in assets:
            file,kind=assets[self.path]
            return self.reply((HERE/file).read_bytes(),kind=kind)
        if self.path=="/api/state":
            return self.reply(summary())
        match = re.fullmatch(r"/api/repos/([^/]+)/files", self.path)
        if match:
            name = unquote(match[1])
            if name not in cfg["repos"]:
                return self.reply({},404)
            try:
                return self.reply({"files": tracked_files(name)})
            except (OSError, ValueError, subprocess.SubprocessError):
                return self.reply({"error":"Could not read tracked files"},400)
        for item in history():
            if self.path=="/api/runs/"+item["id"]:
                return self.reply(detail(item))
        self.reply({},404)

    def do_POST(self):
        if not self.valid() or self.headers.get("Origin")!=ORIGIN or self.headers.get("X-Monolith")!=TOKEN:
            return self.reply({},403)
        try:
            size=int(self.headers.get("Content-Length",0))
            if not 0<size<=65536:
                raise ValueError("Invalid request length")
            payload=json.loads(self.rfile.read(size))
            if self.path=="/api/start":
                return self.reply(start(payload))
            if self.path=="/api/stop":
                with LOCK:
                    proc = active.get("proc") if active and active["id"]==payload["id"] else None
                    if proc is not None and proc.poll() is None:
                        proc.send_signal(signal.SIGINT)
                        return self.reply({})
                raise ValueError("Run already ended")
            if self.path=="/api/dismiss":
                if (read(STATE/"draft.json",{}) or {}).get("id")==payload["id"]:
                    (STATE/"draft.json").unlink(missing_ok=True)
                return self.reply({})
            self.reply({},404)
        except (OSError,ValueError,KeyError,AttributeError,TypeError,subprocess.SubprocessError) as exc:
            self.reply({"error":str(exc)},400)


if __name__=="__main__":
    os.umask(0o077)
    parser=argparse.ArgumentParser()
    parser.add_argument("--configure",type=Path)
    parser.add_argument("--antigravity",action="store_true")
    parser.add_argument("--repo",nargs=2,metavar=("NAME","DIRECTORY"))
    parser.add_argument("--campaign",nargs=3,metavar=("NAME","DIRECTORY","ATTEMPTS"),
                        help="show read-only progress of a benchmark campaign directory")
    parser.add_argument("--forget-campaign",metavar="NAME")
    args=parser.parse_args()
    STATE.mkdir(parents=True,exist_ok=True,mode=0o700)
    (STATE/"tmp").mkdir(mode=0o700,exist_ok=True)
    if args.configure:
        cfg=json.loads(args.configure.read_text())
        runtime_options({})
        save(STATE/"config.json",cfg)
    if args.antigravity:
        MCP.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        config=json.loads(MCP.read_text()) if MCP.exists() else {}
        if MCP.is_symlink() or config.setdefault("mcpServers",{}).get("monolith",command())!=command():
            raise SystemExit("Existing configuration needs review")
        config["mcpServers"]["monolith"]=command()
        save(MCP,config)
    if args.repo:
        label,directory=args.repo
        repo=Path(directory).resolve(strict=True)
        if not (repo/".git").is_dir() or git(repo,"status","--porcelain","--untracked-files=all"):
            raise SystemExit("Use a clean ordinary Git checkout")
        cfg=json.loads((STATE/"config.json").read_text())
        cfg["repos"][label]=str(repo)
        save(STATE/"config.json",cfg)
    if args.campaign or args.forget_campaign:
        cfg=json.loads((STATE/"config.json").read_text())
        if args.campaign:
            label,directory,total=args.campaign
            if not total.isdigit() or int(total) < 1:
                raise SystemExit("ATTEMPTS must be a positive integer")
            cfg.setdefault("campaigns",{})[label]=dict(dir=str(Path(directory).resolve(strict=True)),total=int(total))
        else:
            cfg.get("campaigns",{}).pop(args.forget_campaign,None)
        save(STATE/"config.json",cfg)
    if args.configure or args.antigravity or args.repo or args.campaign or args.forget_campaign:
        sys.exit()
    cfg=json.loads((STATE/"config.json").read_text())
    def shutdown(*_):
        current = active
        proc = current.get("proc") if current else None
        if proc is not None and proc.poll() is None:
            proc.send_signal(signal.SIGINT)
            try:
                proc.wait(timeout=25)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
        raise SystemExit(0)
    signal.signal(signal.SIGTERM,shutdown)
    ThreadingHTTPServer(("127.0.0.1",PORT),Handler).serve_forever()
