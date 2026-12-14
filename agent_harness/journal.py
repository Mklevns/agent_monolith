"""Private, append-only attempt log. Recovery never dispatches a tool."""

import json
import os
import re
import time
from collections.abc import Collection
from pathlib import Path
from tempfile import NamedTemporaryFile

from .common import Clock, Record, Tree
from .common import encoded as encoded
from .common import sha as sha
from .schema import decode
from .snapshot import export, validate


def sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish(path: Path, data: bytes) -> None:
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(tmp, path)
            sync_dir(path.parent)
        finally:
            tmp.unlink(missing_ok=True)


def store(path: Path, obj: object, *, preserve_order: bool = False) -> None:
    data = json.dumps(obj, allow_nan=False).encode() if preserve_order else encoded(obj)
    publish(path, data + b"\n")


class Journal:
    def __init__(
        self, root: Path, initial: Tree, task: str, config: Record, clock: Clock = time.monotonic
    ) -> None:
        self.root, self.clock = root, clock
        self.start = clock()
        self.measuring = bool(config.get("benchmark"))
        self.seq = 0
        self.previous: str | None = None
        self.pending: str | None = None
        self.tree = initial
        root.mkdir(mode=0o700, parents=True, exist_ok=False)
        sync_dir(root.parent)
        (root / "trees").mkdir(mode=0o700)
        store(root / "manifest.json", dict(config=config, task=task))
        self.event(
            "begin",
            tree=self.checkpoint(initial),
            config=sha(encoded(config)),
            task=sha(task.encode()),
        )

    def checkpoint(self, tree: Tree) -> str:
        data = encoded(tree)
        key = sha(data)
        path = self.root / "trees" / key
        if not path.exists():
            publish(path, data)
        elif sha(path.read_bytes()) != key:
            raise ValueError("checkpoint integrity failure")
        return key

    def blob(self, data: bytes) -> str:
        """Keep host-only evidence (script text, call arguments) under its SHA-256; return the hash."""
        key = sha(data)
        path = self.root / "blobs" / key
        if not path.exists():
            path.parent.mkdir(mode=0o700, exist_ok=True)
            publish(path, data)
        return key

    def event(self, kind: str, **fields: object) -> None:
        row = dict(
            kind=kind,
            seq=self.seq,
            previous=self.previous,
            run_id=self.root.name,
            elapsed_s=round(self.clock() - self.start, 6),
            **fields,
        )
        digest = sha(encoded(row))
        with (self.root / "events.jsonl").open("ab") as stream:
            stream.write(encoded(dict(row, digest=digest)) + b"\n")
            stream.flush()
            os.fsync(stream.fileno())
        if not self.seq:
            sync_dir(self.root)
        self.seq += 1
        self.previous = digest

    def intent(self, key: str, tool: str, args: Record, number: int) -> None:
        self.event(
            "intent",
            call_id=key,
            tool=tool,
            arguments=self.blob(encoded(args)),
            request=number,
            tree=self.checkpoint(self.tree),
        )
        self.pending = key

    def outcome(self, tree: Tree, response: Record, *, tool_us: int) -> None:
        self.event(
            "outcome",
            call_id=self.pending,
            tree=self.checkpoint(tree),
            status=response["status"],
            # Host-only copy of what the model saw. The key equals the recorded hash.
            result_sha256=self.blob(encoded(response)),
            error_code=response.get("error_code"),
            exit_code=response.get("exit_code"),
            **(
                dict(tool_us=tool_us, truncated=response.get("truncated", False))
                if self.measuring
                else {}
            ),
        )
        self.tree = tree
        self.pending = None


def patch_info(
    root: Path,
    before: Tree,
    after: Tree,
    allowed: Collection[str],
    filename: str = "changes.patch",
    *,
    write_patch: bool = True,
) -> Record:
    data = export(before, after, allowed)
    paths = sorted(path for path in set(before) | set(after) if before.get(path) != after.get(path))
    if data and write_patch:
        publish(root / filename, data)
    return dict(
        patch_path=str(root / filename) if data and write_patch else None,
        patch_sha256=sha(data) if data else None,
        changed_paths=paths,
    )


def recover(root: Path, *, write_patch: bool = True) -> Record:
    """Ignore an incomplete last line, never promote an orphan snapshot."""
    root = Path(root)
    manifest = decode((root / "manifest.json").read_text())
    allowed = set(manifest["config"]["allowed"])
    initial = latest = pending = final = previous = None
    requests = 0
    torn = False
    confirmed = set()
    pending_trees: set[str] = set()

    def load_checkpoint(key: object) -> Tree:
        if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{64}", key):
            raise ValueError("invalid checkpoint")
        path = root / "trees" / key
        if path.is_symlink():
            raise ValueError("linked checkpoint")
        data = path.read_bytes()
        if sha(data) != key:
            raise ValueError("corrupt checkpoint")
        return validate(decode(data.decode()), allowed)

    with (root / "events.jsonl").open("rb") as events:
        for sequence, line in enumerate(events):
            if not line.endswith(b"\n"):
                torn = True
                break
            row = decode(line.decode())
            check = row.pop("digest")
            if (
                row["seq"] != sequence
                or row["previous"] != previous
                or check != sha(encoded(row))
                or row["run_id"] != root.name
                or final is not None
            ):
                raise ValueError("corrupt journal")
            previous = check
            kind = row["kind"]
            if sequence == 0 and (
                kind != "begin"
                or row["config"] != sha(encoded(manifest["config"]))
                or row["task"] != sha(manifest["task"].encode())
            ):
                raise ValueError("manifest mismatch")
            if kind in ("begin", "outcome", "intent"):
                key = row["tree"]
                tree = load_checkpoint(key)
                confirmed.add(key)
                if kind == "begin":
                    initial = latest = tree
                elif kind == "intent":
                    if pending or tree != latest:
                        raise ValueError("invalid intent")
                    pending = row["call_id"]
                    pending_trees.clear()
                else:
                    if not pending or pending != row["call_id"]:
                        raise ValueError("unpaired outcome")
                    confirmed.update(pending_trees)
                    pending_trees.clear()
                    latest, pending = tree, None
            elif kind in ("bridge_intent", "bridge_outcome", "script_end"):
                if not pending:
                    raise ValueError("unpaired bridge event")
                key = row.get("tree")
                if key is not None:
                    load_checkpoint(key)
                    pending_trees.add(key)
            elif kind == "request":
                requests += 1
            elif kind == "terminal":
                final = row
    if initial is None or latest is None:
        raise ValueError("no durable initial snapshot")
    status = (
        "unknown_execution_state"
        if pending or torn
        else (final["status"] if final else "interrupted")
    )
    info = patch_info(root, initial, latest, allowed, "recovered.patch", write_patch=write_patch)
    if final and final.get("patch_sha256") != info["patch_sha256"]:
        raise ValueError("terminal patch mismatch")
    if final:
        info["tokens"] = final["tokens"]
        info["elapsed_s"] = final["elapsed_s"]
        info["preflights"] = final.get("preflights", requests)
        if "timing_s" in final:
            info["timing_s"] = final["timing_s"]
    if status == "verified" and manifest["config"].get("require_teardown"):
        result = root / "result.json"
        saved = decode(result.read_text()) if result.exists() else {}
        if (
            saved.get("status") != "verified"
            or not saved.get("teardown_complete")
            or saved.get("patch_sha256") != info["patch_sha256"]
            or saved.get("config_hash") != sha(encoded(manifest["config"]))
        ):
            status = "infrastructure_error"
        else:
            info["verification"] = saved["verification"]
    return dict(
        run_id=root.name,
        status=status,
        requests=requests,
        evidence_dir=str(root),
        stop_reason="unconfirmed operation" if pending or torn else "journal inspection",
        pending_call=pending,
        torn_record=torn,
        unconfirmed_checkpoints=sorted(
            p.name for p in (root / "trees").iterdir() if p.name not in confirmed
        ),
        **info,
    )
