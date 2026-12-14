"""Private, append-only attempt log. Recovery never dispatches a tool."""
import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
import time

from .snapshot import export, validate
from .schema import decode


def encoded(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish(path, data):
    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.replace(tmp, path)
            sync_dir(path.parent)
        finally:
            tmp.unlink(missing_ok=True)


def store(path, obj):
    publish(path, encoded(obj)+b"\n")


class Journal:
    def __init__(self, root, initial, task, config, clock=time.monotonic):
        self.root, self.clock = root, clock
        self.start = clock()
        self.measuring = bool(config.get("benchmark"))
        self.seq = 0
        self.previous = None
        self.pending = None
        self.tree = initial
        root.mkdir(mode=0o700, parents=True, exist_ok=False)
        sync_dir(root.parent)
        (root/"trees").mkdir(mode=0o700)
        store(root/"manifest.json", dict(config=config, task=task))
        self.event("begin", tree=self.checkpoint(initial), config=sha(encoded(config)),
                   task=sha(task.encode()))

    def checkpoint(self, tree):
        data = encoded(tree)
        key = sha(data)
        path = self.root/"trees"/key
        if not path.exists():
            publish(path, data)
        elif sha(path.read_bytes()) != key:
            raise ValueError("checkpoint integrity failure")
        return key

    def event(self, kind, **fields):
        row = dict(kind=kind, seq=self.seq, previous=self.previous, run_id=self.root.name,
                   elapsed_s=round(self.clock()-self.start,6), **fields)
        digest = sha(encoded(row))
        with (self.root/"events.jsonl").open("ab") as f:
            f.write(encoded(dict(row,digest=digest))+b"\n")
            f.flush()
            os.fsync(f.fileno())
        if not self.seq:
            sync_dir(self.root)
        self.seq += 1
        self.previous = digest

    def intent(self, key, tool, args, number):
        self.event("intent", call_id=key, tool=tool, arguments=sha(encoded(args)),
                   request=number, tree=self.checkpoint(self.tree))
        self.pending = key

    def outcome(self, tree, response, *, tool_us):
        self.event("outcome", call_id=self.pending, tree=self.checkpoint(tree),
                   status=response["status"], result_sha256=sha(encoded(response)),
                   error_code=response.get("error_code"), exit_code=response.get("exit_code"),
                   **(dict(tool_us=tool_us,truncated=response.get("truncated",False)) if self.measuring else {}))
        self.tree = tree
        self.pending = None


def patch_info(root, before, after, allowed, filename="changes.patch", *, write_patch=True):
    data = export(before, after, allowed)
    paths = sorted(k for k in set(before)|set(after) if before.get(k)!=after.get(k))
    if data and write_patch:
        publish(root/filename, data)
    return dict(patch_path=str(root/filename) if data and write_patch else None,
                patch_sha256=sha(data) if data else None, changed_paths=paths)


def recover(root, *, write_patch=True):
    """Ignore an incomplete last line, never promote an orphan snapshot."""
    root = Path(root)
    manifest = decode((root/"manifest.json").read_text())
    allowed = set(manifest["config"]["allowed"])
    initial = latest = pending = final = previous = None
    requests = 0
    torn = False
    confirmed = set()
    with (root/"events.jsonl").open("rb") as events:
        for i,line in enumerate(events):
            if not line.endswith(b"\n"):
                torn = True
                break
            row = decode(line.decode())
            check = row.pop("digest")
            if (row["seq"]!=i or row["previous"]!=previous or check!=sha(encoded(row))
                    or row["run_id"]!=root.name or final is not None):
                raise ValueError("corrupt journal")
            previous = check
            kind = row["kind"]
            if i==0 and (kind!="begin" or row["config"]!=sha(encoded(manifest["config"]))
                         or row["task"]!=sha(manifest["task"].encode())):
                raise ValueError("manifest mismatch")
            if kind in ("begin","outcome","intent"):
                key = row["tree"]
                if not re.fullmatch("[a-f0-9]{64}", key):
                    raise ValueError("invalid checkpoint")
                path = root/"trees"/key
                if path.is_symlink():
                    raise ValueError("linked checkpoint")
                data = path.read_bytes()
                if sha(data)!=key:
                    raise ValueError("corrupt checkpoint")
                tree = validate(decode(data.decode()),allowed)
                confirmed.add(key)
                if kind=="begin":
                    initial = latest = tree
                elif kind=="intent":
                    if pending or tree!=latest:
                        raise ValueError("invalid intent")
                    pending = row["call_id"]
                else:
                    if not pending or pending!=row["call_id"]:
                        raise ValueError("unpaired outcome")
                    latest, pending = tree, None
            elif kind=="request":
                requests += 1
            elif kind=="terminal":
                final = row
    if initial is None:
        raise ValueError("no durable initial snapshot")
    status = "unknown_execution_state" if pending or torn else (
        final["status"] if final else "interrupted")
    info = patch_info(root,initial,latest,allowed,"recovered.patch",write_patch=write_patch)
    if final and final.get("patch_sha256")!=info["patch_sha256"]:
        raise ValueError("terminal patch mismatch")
    if final:
        info["tokens"]=final["tokens"]
        info["elapsed_s"]=final["elapsed_s"]
        info["preflights"]=final.get("preflights",requests)
        if "timing_s" in final:
            info["timing_s"]=final["timing_s"]
    if status=="verified" and manifest["config"].get("require_teardown"):
        result=root/"result.json"
        saved=decode(result.read_text()) if result.exists() else {}
        if (saved.get("status")!="verified" or not saved.get("teardown_complete")
                or saved.get("patch_sha256")!=info["patch_sha256"]
                or saved.get("config_hash")!=sha(encoded(manifest["config"]))):
            status="infrastructure_error"
        else:
            info["verification"]=saved["verification"]
    return dict(run_id=root.name,status=status,requests=requests,evidence_dir=str(root),
                stop_reason="unconfirmed operation" if pending or torn else "journal inspection",
                pending_call=pending,torn_record=torn,unconfirmed_checkpoints=sorted(
                    p.name for p in (root/"trees").iterdir() if p.name not in confirmed),**info)
