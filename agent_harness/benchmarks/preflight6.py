"""Offline Phase 6 design, provenance and paired-index checks. No model calls.

The host-built values in HOST_KEYS (benchmark image, routes driver, grader identity) are
pinned by the schedule after `run6.py requalify` reports them on the qualified host. The
values frozen from the parent run are kept under superseded_host_values for the record.
"""

import json
import subprocess
from pathlib import Path

from ..common import Record, require
from ..common import encoded as canonical
from ..common import sha as digest

SCHEDULE = Path("Phase6-Trial-Schedule.json")
PIN = "301e8c354dfff423b7246504d59b1c513a7250ecaa12a4a0d0b9ed693ad6662b"
ARMS: dict[str, Record] = {"5A": {"feature": None}, "5B": {"feature": "verify_on_stop"}}
HOST_KEYS = ("rootfs_sha256", "driver_sha256", "grader")


def is_hash(value):
    return (
        isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)
    )


def config_hashes(reference, arms):
    return {a: digest(canonical({**reference, **cfg})) for a, cfg in arms.items()}


def check_host_pins(spec):
    ref = spec["reference_settings"]
    require(spec.get("host_pins") in ("pending", "pinned"), "host pin status")
    pending = spec["host_pins"] == "pending"
    require(
        all((ref[k] is None) if pending else is_hash(ref[k]) for k in HOST_KEYS), "host pin values"
    )


def require_pinned(spec):
    require(
        spec["host_pins"] == "pinned",
        "host pins pending: run the campaign's requalify step, then --write --host-pins",
    )


def with_host_pins(spec, host_pins):
    """Return spec with HOST_KEYS set from host_pins (None: pending) and digests recomputed."""
    host_pins = host_pins or {}
    require(not host_pins or set(host_pins) == set(HOST_KEYS), "supply every host pin")
    require(all(is_hash(v) for v in host_pins.values()), "host pins must be SHA-256 hex")
    ref = {**spec["reference_settings"], **{k: host_pins.get(k) for k in HOST_KEYS}}
    out = dict(spec, reference_settings=ref, host_pins="pinned" if host_pins else "pending")
    out["config_sha256"] = config_hashes(ref, spec["arms"])
    return out


def validate(spec):
    require(spec["arms"] == ARMS, "feature drift")
    expected: list[Record] = []
    for r in range(1, 4):
        for n in range(1, 6):
            for language in "PR":
                arms = ("5A", "5B") if (r + n + (language == "R")) % 2 == 0 else ("5B", "5A")
                for arm in arms:
                    expected.append(
                        dict(
                            order=len(expected) + 1,
                            pair=f"{language}{n}-{r}",
                            arm=arm,
                            holdout=n == 5,
                        )
                    )
    require(canonical(spec["trials"]) == canonical(expected), "invalid schedule")
    check_host_pins(spec)
    require(set(spec["superseded_host_values"]) == set(HOST_KEYS), "superseded host values")
    require(
        config_hashes(spec["reference_settings"], ARMS) == spec["config_sha256"],
        "configuration drift",
    )


def design():
    data = SCHEDULE.read_bytes()
    require(digest(data) == PIN, "schedule file changed")
    spec = json.loads(data)
    validate(spec)
    return spec


def git(*args):
    return subprocess.check_output(["git", *args]).strip()


def provenance():
    spec = design()
    require(Path(git("rev-parse", "--show-toplevel").decode()) == Path.cwd(), "wrong checkout")
    require(not git("status", "--porcelain", "--untracked-files=all"), "dirty checkout")
    require(
        git("show", "HEAD:" + str(SCHEDULE)) == SCHEDULE.read_bytes().strip(), "schedule revision"
    )
    tree = subprocess.check_output(["git", "archive", "--format=tar", "HEAD"])
    return dict(
        commit=git("rev-parse", "HEAD").decode(),
        tree=git("rev-parse", "HEAD^{tree}").decode(),
        archive_sha256=digest(tree),
        schedule_sha256=PIN,
        config_sha256=spec["config_sha256"],
    )


def check_manifest(path):
    require(
        path.is_file() and not path.is_symlink() and not path.stat().st_mode & 0o222,
        "manifest must be a read-only regular file",
    )
    m = json.loads(path.read_bytes())
    require(m["provenance"] == provenance(), "revision mismatch")
    require(canonical(m["settings"]) == canonical(design()["reference_settings"]), "settings drift")
    require(m["arms"] == ARMS, "arm drift")
    for key in (
        "runtime_sha256",
        "executable_sha256",
        "qualification_sha256",
        "environment_sha256",
    ):
        value = m[key]
        require(
            isinstance(value, str)
            and len(value) == 64
            and all(c in "0123456789abcdef" for c in value),
            key,
        )
    # The caller must still compare these digests against live assets before launch.


def rebuild(db, trials, events, manifest_hash):
    """Reconstruct a fresh ordering index from durable start/finish events."""
    db.execute("""CREATE TABLE attempts(arm TEXT, pair TEXT, sequence INTEGER UNIQUE,
                holdout INTEGER, status TEXT, PRIMARY KEY(arm,pair))""")
    count = 0
    pending = False
    for event in events:
        require(count < len(trials), "extra trial")
        row = trials[count]
        require(event["manifest"] == manifest_hash, "manifest mismatch")
        require(all(canonical(event[k]) == canonical(row[k]) for k in row), "unexpected key")
        if not pending:
            require(event["kind"] == "start", "missing start")
            db.execute(
                "INSERT INTO attempts VALUES(?,?,?,?, 'interrupted')",
                (row["arm"], row["pair"], row["order"], row["holdout"]),
            )
            pending = True
        else:
            require(
                event["kind"] == "finish"
                and event["status"] in ("verified", "failed", "infrastructure"),
                "invalid finish",
            )
            db.execute(
                "UPDATE attempts SET status=? WHERE sequence=?", (event["status"], count + 1)
            )
            pending = False
            count += 1
    if pending:
        return "invalid"
    if count < len(trials):
        return "paused"
    return "complete"


def pairs(db):
    rows = db.execute("""SELECT a.pair,a.holdout,a.status,b.status FROM attempts a
        JOIN attempts b ON a.pair=b.pair AND a.holdout=b.holdout
        WHERE a.arm='5A' AND b.arm='5B' ORDER BY a.sequence""").fetchall()
    require(
        len(rows) == 30
        and sum(r[1] for r in rows) == 6
        and all(s in ("verified", "failed", "infrastructure") for r in rows for s in r[2:]),
        "incomplete pairs",
    )
    return rows


def holdout_ok(rows):
    held = [r for r in rows if r[1]]
    require(len(held) == 6, "missing holdouts")
    return sum(r[3] == "verified" for r in held) >= sum(r[2] == "verified" for r in held)


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true", help="rewrite the schedule's host pins")
    parser.add_argument("--host-pins", type=Path, help="host_pins.json from run6.py requalify")
    parser.add_argument("--manifest", type=Path)
    args = parser.parse_args()
    if args.write:
        pins = json.loads(args.host_pins.read_text())["host_pins"] if args.host_pins else None
        spec = with_host_pins(json.loads(SCHEDULE.read_bytes()), pins)
        validate(spec)
        data = (json.dumps(spec, indent=2, sort_keys=False) + "\n").encode()
        SCHEDULE.write_bytes(data)
        print(digest(data))
        return
    if args.manifest:
        check_manifest(args.manifest)
    print(json.dumps(provenance(), indent=2))


if __name__ == "__main__":
    main()
