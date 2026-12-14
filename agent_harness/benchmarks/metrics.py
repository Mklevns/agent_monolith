"""The evidence directory is authoritative. SQLite is a rebuildable index."""

import json
import sqlite3
import statistics
from collections import Counter
from contextlib import closing
from pathlib import Path

from ..common import digest, encoded, ensure, sha
from ..journal import publish, recover, store
from .benchmark import ALL, DEV, SCHEDULE
from .qualification import load
from .sweep import memory_stats

SCHEMA = """
CREATE TABLE suites(id TEXT PRIMARY KEY, profile TEXT, revision TEXT, created TEXT, eligible INTEGER DEFAULT 0);
CREATE TABLE fixtures(task TEXT PRIMARY KEY, split TEXT, revision TEXT, grader TEXT);
CREATE TABLE controls(task TEXT REFERENCES fixtures, name TEXT, status TEXT, PRIMARY KEY(task,name));
CREATE TABLE attempts(tag TEXT PRIMARY KEY, ordinal INTEGER UNIQUE, task TEXT REFERENCES fixtures,
 trial INTEGER CHECK(trial BETWEEN 1 AND 3), status TEXT DEFAULT 'pending', cause TEXT, elapsed_us INTEGER,
 start_ns INTEGER, end_ns INTEGER, started TEXT, ended TEXT, requests INTEGER, malformed INTEGER,
 edit_misses INTEGER, truncations INTEGER, tool_us INTEGER, prompt INTEGER, generated INTEGER, evaluated INTEGER,
 cached INTEGER, patch TEXT, verdict TEXT, trace TEXT, config TEXT, seed INTEGER, hooks_us INTEGER DEFAULT 0,
 rebuilds INTEGER DEFAULT 0, UNIQUE(task,trial));
CREATE TABLE requests(tag TEXT REFERENCES attempts, n INTEGER, prompt INTEGER, generated INTEGER, evaluated INTEGER,
 cached INTEGER, prefill_ms REAL, decode_ms REAL, count_us INTEGER, model_us INTEGER, PRIMARY KEY(tag,n));
CREATE TABLE tool_events(tag TEXT REFERENCES attempts, seq INTEGER, tool TEXT, status TEXT, error TEXT,
 truncated INTEGER, us INTEGER, PRIMARY KEY(tag,seq));
CREATE TABLE gpu_samples(tag TEXT REFERENCES attempts, n INTEGER, device TEXT, time REAL, used INTEGER, free INTEGER,
 PRIMARY KEY(tag,n,device));
"""


def database(root):
    db = sqlite3.connect(root / "baseline.sqlite")
    db.execute("PRAGMA foreign_keys=ON")
    return db


def initialize(root):
    meta = load(root / "manifest.json")
    with closing(database(root)) as db, db:
        db.executescript(SCHEMA)
        db.execute(
            "INSERT INTO suites VALUES(?,?,?,?,0)",
            (
                meta["suite"],
                meta["profile_hash"],
                meta["profile"]["source_revision"],
                meta["created"],
            ),
        )
        for k, f in load(root / "fixtures.json").items():
            db.execute(
                "INSERT INTO fixtures VALUES(?,?,?,?)",
                (k, f["split"], f["commit"], f["grader_hash"]),
            )
        for k, rows in load(root / "controls.json").items():
            db.executemany(
                "INSERT INTO controls VALUES(?,?,?)", [(k, n, v["status"]) for n, v in rows.items()]
            )
        for i, tag in enumerate(SCHEDULE):
            db.execute(
                "INSERT INTO attempts(tag,ordinal,task,trial) VALUES(?,?,?,?)",
                (tag, i, tag[:2], int(tag[-1])),
            )


def events(path):
    file = path / "events.jsonl"
    return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []


def insert(root, tag):
    ensure(tag in SCHEDULE, "holdout or unknown trial")
    path = root / "attempts" / tag
    rec = load(path / "record.json")
    r = load(path / "result.json")
    rows = events(path)
    split = "experiment" in load(root / "manifest.json")
    calls = {e["call_id"]: e["tool"] for e in rows if e["kind"] == "intent"}
    usage = {e["request"]: e for e in rows if e["kind"] == "usage"}
    with closing(database(root)) as db, db:
        for e in rows:
            if e["kind"] == "request":
                n = e["request"]
                u = usage.get(n, {})
                db.execute(
                    "INSERT INTO requests VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        tag,
                        n,
                        e["input_tokens"],
                        *(
                            u.get(k)
                            for k in (
                                "generated",
                                "evaluated",
                                "cached",
                                "prefill_ms",
                                "decode_ms",
                                "count_us",
                                "model_us",
                            )
                        ),
                    ),
                )
            if e["kind"] == "outcome":
                db.execute(
                    "INSERT INTO tool_events VALUES(?,?,?,?,?,?,?)",
                    (
                        tag,
                        e["seq"],
                        calls[e["call_id"]],
                        e["status"],
                        e["error_code"],
                        e["truncated"],
                        e["tool_us"],
                    ),
                )
        for i, s in enumerate(load(path / "gpu.json")):
            for gpu, v in s["cards"].items():
                db.execute(
                    "INSERT INTO gpu_samples VALUES(?,?,?,?,?,?)",
                    (tag, i, gpu, s["time"], v["used"], v["free"]),
                )
        tool = db.execute(
            """SELECT coalesce(sum(error IN ('no_match','ambiguous_match')),0),
            coalesce(sum(truncated),0),coalesce(sum(us),0) FROM tool_events WHERE tag=?""",
            (tag,),
        ).fetchone()
        db.execute(
            "UPDATE attempts SET hooks_us=?,rebuilds=? WHERE tag=?",
            (
                sum(e["us"] for e in rows if e["kind"] == "public_check"),
                sum(e["kind"] == "rebuild" for e in rows),
                tag,
            ),
        )
        db.execute(
            """UPDATE attempts SET status=?,cause=?,elapsed_us=?,start_ns=?,end_ns=?,started=?,ended=?,
        requests=?,malformed=?,edit_misses=?,truncations=?,tool_us=?,prompt=?,generated=?,evaluated=?,cached=?,
        patch=?,verdict=?,trace=?,config=?,seed=? WHERE tag=?""",
            (
                r["status"],
                r["stop_reason"],
                *(rec[k] for k in ("elapsed_us", "start_ns", "end_ns", "started", "ended")),
                r["requests"],
                sum(e["kind"] == "rejected" and (not split or e["code"] != "denied") for e in rows),
                *tool,
                *(r["tokens"][k] for k in ("prompt", "generated", "evaluated", "cached")),
                r["patch_sha256"],
                (r["verification"] or {}).get("status"),
                f"attempts/{tag}/events.jsonl" if rows else None,
                r.get("config_hash"),
                load(root / "manifest.json")["profile"]["seed"],
                tag,
            ),
        )


BLOCKERS = {"infrastructure_error", "unknown_execution_state", "interrupted"}


def solves_per_hour(wins, times_us):
    """Count active trial time, excluding gaps between trials."""
    elapsed = sum(times_us)
    return 3.6e9 * wins / elapsed if elapsed else None


def summarize(rows):
    finished = [r for r in rows if r["status"] != "pending"]
    wins = [r for r in finished if r["status"] == "verified"]
    counts = Counter(r["task"] for r in wins)
    times = [r["elapsed_us"] for r in finished]
    span = (finished[-1]["end_ns"] - finished[0]["start_ns"]) / 1e9 if finished else 0
    return dict(
        planned=len(rows),
        attempted=len(finished),
        pending=len(rows) - len(finished),
        verified=len(wins),
        eligible=len(finished) == 24 and not any(r["status"] in BLOCKERS for r in finished),
        by_task={k: counts[k] for k in DEV},
        by_language={
            language: sum(counts[k] for k in DEV if k[0] == language) for language in "PR"
        },
        solved_once=len(counts),
        solved_all=sum(v == 3 for v in counts.values()),
        outcomes=dict(Counter(r["status"] for r in finished)),
        median_s=statistics.median(times) / 1e6 if times else None,
        wall_s=span,
        solves_per_hour=solves_per_hour(len(wins), times),
        totals={
            k: sum(r[k] or 0 for r in finished)
            for k in (
                "elapsed_us",
                "requests",
                "prompt",
                "generated",
                "evaluated",
                "cached",
                "malformed",
                "edit_misses",
                "truncations",
                "tool_us",
            )
        },
    )


def reconcile(root, db, rows):
    meta = load(root / "manifest.json")
    end = load(root / "finish.json")
    ensure(
        end["manifest"] == digest(root / "manifest.json")
        and meta["profile_hash"] == sha(encoded(meta["comparison"])),
        "manifest",
    )
    ensure(load(root / "schedule.json") == SCHEDULE == [r["tag"] for r in rows], "schedule")
    ensure(
        set(end["records"])
        == {r["tag"] for r in rows if r["status"] != "pending"}
        == {p.name for p in (root / "attempts").iterdir() if p.is_dir()},
        "record inventory",
    )
    q = load(root / "qualification.json")
    ensure(sha(encoded(q)) == meta["qualification"] and q["controls"] == 40, "qualification")
    for k, v in q["hashes"].items():
        ensure(digest(root / k) == v, "qualification artifact " + k)
    for k in ALL:
        controls = dict(db.execute("SELECT name,status FROM controls WHERE task=?", (k,)))
        ensure(
            controls
            == dict(
                broken="failed_checks",
                reference="verified",
                noop="failed_checks",
                disabled="failed_checks",
            ),
            "control " + k,
        )
    peaks: dict[str, int] = {}
    previous = 0
    for row in rows:
        tag = row["tag"]
        if row["status"] == "pending":
            continue
        path = root / "attempts" / tag
        ensure(digest(path / "record.json") == end["records"][tag], "record " + tag)
        rec = load(path / "record.json")
        for f, h in rec["hashes"].items():
            ensure(digest(path / f) == h, "trace hash " + tag + " " + f)
        ensure(
            rec["profile"] == meta["profile_hash"]
            and rec["tag"] == tag
            and rec["status"] == row["status"],
            tag,
        )
        ensure(
            rec["start_ns"] >= previous
            and rec["end_ns"] >= rec["start_ns"]
            and (rec["end_ns"] - rec["start_ns"]) // 1000 == row["elapsed_us"]
            and (rec["start_ns"], rec["end_ns"]) == (row["start_ns"], row["end_ns"]),
            "time " + tag,
        )
        previous = rec["end_ns"]
        if row["status"] in BLOCKERS:
            continue
        cfg = load(path / "manifest.json")
        fixture = load(root / "fixtures.json")[tag[:2]]
        ensure(
            cfg["config"]["fixture"] == tag[:2]
            and cfg["config"]["fixture_hash"] == fixture["fixture_hash"]
            and cfg["config"]["initial"] == fixture["inputs"]
            and sha(cfg["task"].encode()) == fixture["task_hash"]
            and sha(encoded(cfg["config"])) == row["config"]
            and cfg["config"]["benchmark"] == rec["profile"],
            "config " + tag,
        )
        ensure(all(cfg["config"][k] == v for k, v in meta["profile"].items()), "profile " + tag)
        saved = recover(path, write_patch=False)
        ensure(
            saved["status"] == row["status"] and saved["patch_sha256"] == row["patch"],
            "journal " + tag,
        )
        if row["patch"]:
            ensure(digest(path / "changes.patch") == row["patch"], "patch " + tag)
        if row["status"] == "verified":
            verdict = saved["verification"]
            ensure(
                row["patch"]
                and verdict["patch_sha256"] == row["patch"]
                and verdict["status"] == row["verdict"] == "verified"
                and verdict["checks"]
                and all(
                    c["unchanged"] and not c["omitted"] and not c["timeout"]
                    for c in verdict["checks"]
                ),
                "verdict " + tag,
            )
        trace = events(path)
        uses = [e for e in trace if e["kind"] == "usage"]
        ensure(
            len(uses) == row["requests"] == saved["requests"] and trace[-1]["kind"] == "terminal",
            "usage " + tag,
        )
        for k in ("prompt", "generated", "cached", "evaluated"):
            values = [e[k] for e in uses]
            recorded = [
                v for (v,) in db.execute(f"SELECT {k} FROM requests WHERE tag=? ORDER BY n", (tag,))
            ]
            total = None if k in ("cached", "evaluated") and None in values else sum(values)
            ensure(values == recorded and total == row[k] == saved["tokens"][k], k + tag)
        ensure(
            sum(
                e["kind"] == "rejected" and ("experiment" not in meta or e["code"] != "denied")
                for e in trace
            )
            == row["malformed"],
            "malformed " + tag,
        )
        outcomes = [e for e in trace if e["kind"] == "outcome"]
        ensure(
            sum(e["tool_us"] for e in outcomes) == row["tool_us"]
            and sum(e["truncated"] for e in outcomes) == row["truncations"]
            and sum(e["error_code"] in ("no_match", "ambiguous_match") for e in outcomes)
            == row["edit_misses"],
            "tools " + tag,
        )
        samples = load(path / "gpu.json")
        gpu = memory_stats(samples)
        ensure(rec["gpu"] == gpu, "GPU " + tag)
        for device, v in gpu.items():
            observed = tuple(
                db.execute(
                    "SELECT count(*),max(used),min(free) FROM gpu_samples WHERE tag=? AND device=?",
                    (tag, device),
                ).fetchone()
            )
            ensure(
                observed == (len(samples), v["peak_used"], v["min_free"]) and v["min_free"] >= 1024,
                "GPU headroom " + tag,
            )
            peaks[device] = max(peaks.get(device, 0), v["peak_used"])
    return peaks


def audit(root, rebuild=False):
    finish = load(root / "finish.json")
    if rebuild:
        import os
        import tempfile

        with tempfile.TemporaryDirectory(dir=root) as td:
            tmp = Path(td)
            for f in ("manifest.json", "fixtures.json", "controls.json", "attempts"):
                (tmp / f).symlink_to((root / f).resolve())
            initialize(tmp)
            for tag in finish["records"]:
                insert(tmp, tag)
            for f in (
                "finish.json",
                "schedule.json",
                "qualification.json",
                "preflight.json",
                "profile.json",
            ):
                (tmp / f).symlink_to((root / f).resolve())
            report = audit(tmp)
            for name in ("baseline.sqlite", "audit.json", "report.json", "report.md"):
                os.replace(tmp / name, root / name)
            return report
    ensure((root / "baseline.sqlite").exists(), "missing index")
    with closing(database(root)) as db, db:
        ensure(
            db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            and not db.execute("PRAGMA foreign_key_check").fetchall(),
            "database",
        )
        db.row_factory = sqlite3.Row
        rows = [dict(r) for r in db.execute("SELECT * FROM attempts ORDER BY ordinal")]
        peaks = reconcile(root, db, rows)
        report = summarize(rows)
        report["eligible"] &= load(root / "manifest.json").get("mode") == "live"
        db.execute("UPDATE suites SET eligible=?", (report["eligible"],))
    report.update(status="pass" if report["eligible"] else "blocked", peak_device_MiB=peaks)
    store(
        root / "audit.json",
        dict(status=report["status"], checked=report["attempted"], manifest=finish["manifest"]),
    )
    store(root / "report.json", dict(report, attempts=rows))
    lines = [
        "# Phase 4 · Untuned baseline",
        "",
        f"**{report['verified']} verified in {report['attempted']} attempts** · {report['pending']} pending",
        "",
        f"Comparison eligible · {report['eligible']}",
        "",
        "| Trial | Outcome | Seconds | Requests | Generated | Evaluated | Cached | Malformed | Edit misses | Truncated |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        lines.append(
            "| "
            + " | ".join(
                str(v) if v is not None else "—"
                for v in [
                    r["tag"],
                    r["status"],
                    round(r["elapsed_us"] / 1e6, 2) if r["elapsed_us"] is not None else None,
                    *(
                        r[k]
                        for k in (
                            "requests",
                            "generated",
                            "evaluated",
                            "cached",
                            "malformed",
                            "edit_misses",
                            "truncations",
                        )
                    ),
                ]
            )
            + " |"
        )
    lines.extend(
        [
            "",
            "## Task results",
            "",
            "| Task | Verified | Attempts | Median seconds |",
            "|---|---:|---:|---:|",
        ]
    )
    for k in DEV:
        ts = [r["elapsed_us"] / 1e6 for r in rows if r["task"] == k and r["elapsed_us"] is not None]
        lines.append(
            f"| {k} | {report['by_task'][k]} | {len(ts)} | {round(statistics.median(ts), 2) if ts else '—'} |"
        )
    lines.extend(["", "## Costs and outcomes", "", "```json", json.dumps(report, indent=2), "```"])
    if "experiment" in load(root / "manifest.json"):
        lines[0] = "# Phase 5 · " + load(root / "manifest.json")["experiment"]["stage"]
    publish(root / "report.md", ("\n".join(lines) + "\n").encode())
    return report
