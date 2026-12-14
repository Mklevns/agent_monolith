"""Offline Phase 7 design, provenance and paired-index checks. No model calls.

python3 -B preflight7.py --write [--host-pins FILE]
                                   regenerates Phase7-Trial-Schedule.json (then update PIN)
python3 -B preflight7.py           prints provenance for the launch manifest

Phase 7 keeps every model, prompt, decoding and budget setting of the Phase 6 reference
profile, but owns the host-built values in HOST_KEYS. They stay null ("pending") until
`run7.py requalify` reports them on the qualified host; freeze and run refuse a pending
schedule. See PHASE7-RUN.md.
(run from the harness root; preflight7.py there is a compatibility entry point)
"""

import json
from pathlib import Path
from typing import Any

from . import benchmark as bench
from . import preflight6 as p6
from .preflight6 import canonical, digest, git, require

SCHEDULE = Path("Phase7-Trial-Schedule.json")
PIN = "18eeb535ea9cde7c9c636c314e0a8cfe87479369564ce4cee9edf71fda36db2c"
ARMS: dict[str, dict[str, str | None]] = {"7A": {"feature": None}, "7B": {"feature": "code_mode"}}
SHAPES = {
    "S1": "search",
    "S2": "search",
    "L1": "chain",
    "A1": "aggregate",
    "P3": "control",
    "P4": "control",
    "R1": "control",
    "R2": "control",
}
ROUNDS = 2
# Built on the host from the current source: the benchmark image, the routes driver and the
# grader implementation identity. Everything else must equal the Phase 6 reference profile.
HOST_KEYS = ("rootfs_sha256", "driver_sha256", "grader")


def trials():
    rows: list[dict[str, Any]] = []
    for r in range(1, ROUNDS + 1):
        for i, key in enumerate(SHAPES):
            arms = ("7A", "7B") if (r + i) % 2 == 0 else ("7B", "7A")
            for arm in arms:
                rows.append(
                    dict(order=len(rows) + 1, pair=f"{key}-{r}", arm=arm, shape=SHAPES[key])
                )
    return rows


def is_hash(value):
    return (
        isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)
    )


def build(host_pins=None):
    """Phase 6 reference profile with Phase 7's own host pins; v3 fixture identities pinned."""
    parent = json.loads(p6.SCHEDULE.read_bytes())
    host_pins = host_pins or {}
    require(set(host_pins) <= set(HOST_KEYS), "unknown host pin")
    require(not host_pins or set(host_pins) == set(HOST_KEYS), "supply every host pin")
    require(all(is_hash(v) for v in host_pins.values()), "host pins must be SHA-256 hex")
    ref = {**parent["reference_settings"], **{k: host_pins.get(k) for k in HOST_KEYS}}
    v3 = {k: v for k, v in bench.plan(tuple(k for k in SHAPES if k in bench.V3)).items()}
    return dict(
        status="design only, launch manifest required",
        host_pins="pinned" if host_pins else "pending",
        parent_schedule=p6.PIN,
        reference_settings=ref,
        v3_fixtures=v3,
        arms=ARMS,
        rules="PHASE7.md",
        rules_sha256=digest(Path("PHASE7.md").read_bytes()),
        config_sha256={a: digest(canonical({**ref, **cfg})) for a, cfg in ARMS.items()},
        trials=trials(),
    )


def validate(spec):
    require(spec["arms"] == ARMS, "feature drift")
    require(not set(SHAPES) & set(bench.V3_SEALED), "holdout exposed")
    require(canonical(spec["trials"]) == canonical(trials()), "invalid schedule")
    parent = json.loads(p6.SCHEDULE.read_bytes())["reference_settings"]
    ref = spec["reference_settings"]
    require(set(ref) == set(parent), "reference profile keys")
    require(
        all(canonical(ref[k]) == canonical(v) for k, v in parent.items() if k not in HOST_KEYS),
        "reference profile drift",
    )
    pending = spec["host_pins"] == "pending"
    require(spec["host_pins"] in ("pending", "pinned"), "host pin status")
    require(
        all((ref[k] is None) if pending else is_hash(ref[k]) for k in HOST_KEYS), "host pin values"
    )
    require(
        spec["rules_sha256"] == digest(Path("PHASE7.md").read_bytes()), "decision rules changed"
    )
    require(
        {a: digest(canonical({**spec["reference_settings"], **cfg})) for a, cfg in ARMS.items()}
        == spec["config_sha256"],
        "configuration drift",
    )
    for key, entry in spec["v3_fixtures"].items():
        require(canonical(bench.plan((key,))[key]) == canonical(entry), "fixture drift: " + key)


def design():
    data = SCHEDULE.read_bytes()
    require(digest(data) == PIN, "schedule file changed")
    spec = json.loads(data)
    validate(spec)
    return spec


def require_pinned(spec):
    require(
        spec["host_pins"] == "pinned",
        "host pins pending: run `run7.py requalify`, then `preflight7.py --write --host-pins`",
    )


def provenance():
    spec = design()
    require(Path(git("rev-parse", "--show-toplevel").decode()) == Path.cwd(), "wrong checkout")
    require(not git("status", "--porcelain", "--untracked-files=all"), "dirty checkout")
    require(
        git("show", "HEAD:" + str(SCHEDULE)) == SCHEDULE.read_bytes().strip(), "schedule revision"
    )
    import subprocess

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
        "bridge_sha256",
        "v3_controls_sha256",
    ):
        value = m[key]
        require(
            isinstance(value, str)
            and len(value) == 64
            and all(c in "0123456789abcdef" for c in value),
            key,
        )


def rebuild(db, rows, events, manifest_hash):
    """Same durable start/finish discipline as Phase 6, keyed by shape instead of holdout."""
    db.execute("""CREATE TABLE attempts(arm TEXT, pair TEXT, sequence INTEGER UNIQUE,
                shape TEXT, status TEXT, PRIMARY KEY(arm,pair))""")
    count, pending = 0, False
    for event in events:
        require(count < len(rows), "extra trial")
        row = rows[count]
        require(event["manifest"] == manifest_hash, "manifest mismatch")
        require(all(canonical(event[k]) == canonical(row[k]) for k in row), "unexpected key")
        if not pending:
            require(event["kind"] == "start", "missing start")
            db.execute(
                "INSERT INTO attempts VALUES(?,?,?,?, 'interrupted')",
                (row["arm"], row["pair"], row["order"], row["shape"]),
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
    return "paused" if count < len(rows) else "complete"


def pairs(db):
    rows = db.execute("""SELECT a.pair,a.shape,a.status,b.status FROM attempts a
        JOIN attempts b ON a.pair=b.pair WHERE a.arm='7A' AND b.arm='7B' ORDER BY a.sequence""").fetchall()
    require(
        len(rows) == len(SHAPES) * ROUNDS
        and all(s in ("verified", "failed", "infrastructure") for r in rows for s in r[2:]),
        "incomplete pairs",
    )
    return rows


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--host-pins", type=Path, help="host_pins.json from run7.py requalify")
    parser.add_argument("--manifest", type=Path)
    args = parser.parse_args()
    if args.write:
        pins = json.loads(args.host_pins.read_text())["host_pins"] if args.host_pins else None
        data = (json.dumps(build(pins), indent=1, sort_keys=True) + "\n").encode()
        SCHEDULE.write_bytes(data)
        print(digest(data))
    else:
        if args.manifest:
            check_manifest(args.manifest)
        print(json.dumps(provenance(), indent=2))


if __name__ == "__main__":
    main()
