"""M2 acceptance. Only fixed scripted cases reach the isolated runner."""

import hashlib
import json
import time
from pathlib import Path

from ..common import Record, digest, ensure
from ..driver import launch
from ..image import build
from ..output import clip, fits, page, result, token_counter, wire
from ..sandbox import Runner
from ..schema import TOOLS, VERSION, parse
from ..tools import Session
from . import phase1
from .probes import protocol, replay


def choice(i, tool, **args):
    fn = dict(name=tool, arguments=json.dumps(args))
    call = dict(id=f"m2-{i}", type="function", function=fn)
    return json.dumps(
        dict(finish_reason="tool_calls", message=dict(role="assistant", tool_calls=[call]))
    )


def scripted(runner, report, counter=len):
    """Replay synthetic input through the same dispatcher used for future agent calls."""
    source = "π\r\nabc\r\naaa"
    initial = {"a.py": [True, source], "big": [False, "a" * 1048576]}
    allowed = set(initial) | {"src/b.py", "out"}
    s = Session(runner, initial, allowed, counter=counter)
    rows: list[Record] = []
    report["golden"] = rows

    def send(name, **args):
        raw = choice(len(rows), name, **args)
        reply = s.dispatch(raw)
        obj = json.loads(reply)
        ensure(fits(obj, counter) and wire(obj) == reply, "result overflow")
        rows.append(
            dict(
                call=json.loads(raw),
                response=obj,
                characters=len(reply),
                tokens_upper_bound=len(reply),
            )
        )
        ensure(
            obj["status"] != "runner_error", "runner failure during " + name + " " + str(s.failure)
        )
        return obj

    try:
        r = send("read_file", path="a.py", start=2, end=2)
        ensure(r["content"] == "2 | abc\r\n", "numbering or CRLF")
        r = send("edit_file", path="a.py", old="abc", new="β")
        ensure(r["workspace_changed"] and s.tree["a.py"] == [True, "π\r\nβ\r\naaa"], "literal edit")
        r = send("write_file", path="src/b.py", content="print('ok')\n\n")
        ensure(
            r["status"] == "ok" and s.tree["src/b.py"] == [False, "print('ok')\n\n"],
            "exclusive creation",
        )
        r = send("bash", command="printf done > out && exit 125")
        ensure(
            r["exit_code"] == 125
            and r["status"] == "nonzero_exit"
            and s.tree["out"] == [False, "done"],
            "exit 125",
        )
        r = send("bash", command="false | true")
        ensure(r["exit_code"] == 1, "pipefail")
        report["M2-01"] = "pass"
        before = s.tree
        invalid: list[tuple[str, Record, str]] = [
            ("edit_file", dict(path="a.py", old="", new="x"), "empty_match"),
            ("edit_file", dict(path="a.py", old="aa", new="x"), "ambiguous_match"),
            ("edit_file", dict(path="a.py", old="none", new="x"), "no_match"),
            ("write_file", dict(path="out", content="x"), "already_exists"),
            ("write_file", dict(path="../out", content="x"), "unsafe_path"),
            ("write_file", dict(path="private", content="x"), "denied"),
            ("bash", dict(command="true", timeout_s=True), "invalid_type"),
            ("extra", {}, "unknown_tool"),
            ("read_file", dict(path="out", extra=True), "invalid_fields"),
        ]
        for tool, args, code in invalid:
            r = send(tool, **args)
            ensure(r.get("error_code") == code and s.tree == before, code)
        r = send("bash", command="printf lost > out; sleep 4", timeout_s=1)
        ensure(r["status"] == "timeout" and s.tree == before, "timeout changed workspace")
        report["M2-02"] = "pass"
        r = send("read_file", path="big")
        ensure(r["next"]["offset"] > 0 and r["truncated"], "giant line")
        r = send("bash", command="printf '\\033[31m\\377'; printf err >&2")
        ensure(
            "stderr_log_id" in r and "\x1b" not in wire(r) and "\ufffd" in r["content"],
            "binary output",
        )
        r = send("bash", command="python3 -c 'print(chr(960)*1400)'")
        path = "log://" + r["log_id"]
        other = Session(runner, {}, set())
        ensure(
            json.loads(other.dispatch(choice(0, "read_file", path=path)))["error_code"]
            == "log_unavailable",
            "cross-run log",
        )
        other.close()
        parts = []
        cursor: Record = {}
        for _ in range(50):
            part = send("read_file", path=path, **cursor)
            parts.append(part["content"])
            if "next" not in part:
                break
            cursor = part["next"]
        ensure("".join(parts) == "π" * 1400 + "\n", "log reconstruction")
        r = send("bash", command="python3 -c 'print(chr(120)*2200000)'")
        ensure(not r["log_complete"] and r["lost_bytes"] == 2200001 - 2097152, "log quota")
        report["M2-03"] = "pass"
        s.deadline = time.monotonic() + 25
        r = send("bash", command="true", timeout_s=90)
        ensure(0 < r["effective_timeout_s"] <= 25 and r["exit_code"] == 0, "deadline")
        report["dispatch_checks"] = "pass"
    finally:
        s.close()


def protocol_checks(out, model, report):
    with launch(out, "protocol", model, 32768, False) as d:
        props = d("props", {})
        ensure(
            props["total_slots"] == 1 and props["default_generation_settings"]["n_ctx"] == 32768,
            "slot",
        )
        report["model"] = model.name
        report["template_sha256"] = hashlib.sha256(props["chat_template"].encode()).hexdigest()
        report["model_flags"] = d.flags
        report.update(protocol(d))
        ensure(report["passed_cases"] == list(range(5)), "native calls")
        for row in d.rows:
            if (
                row["label"].startswith("case-")
                and row["response"]["finish_reason"] == "tool_calls"
            ):
                parse(
                    json.dumps(row["response"]),
                    set(),
                    {"src/main.rs", "lib.rs", "hello.py", "a.py"},
                )
        counter = token_counter(d)
        metrics = []
        for obj in [
            page("π" * 1048576, {}, counter),
            page("x" * 1048576, {}, counter),
            clip(result(content="error\n" * 20000 + "hook\n" * 20000), counter),
            clip(result(content="\x1b[31m\ufffd" * 10000), counter),
        ]:
            text = wire(obj)
            metrics.append(dict(chars=len(text), tokens=counter(text)))
            ensure(fits(obj, counter), "oversized result")
        for item in report.get("golden", []):
            item["tokens"] = counter(wire(item["response"]))
            ensure(item["tokens"] <= 1200, "golden token overflow")
        report["limit_probes"] = metrics
        sizes = [len(d.rows)]
        ensure(all(r["preflight"] == r["actual"] for r in d.rows), "protocol count")
    for arm in ("same", "edit"):
        with launch(out, arm, model, 32768, False) as d:
            replay(d, arm == "edit")
            ensure(
                len(d.rows) == 20 and all(r["preflight"] == r["actual"] for r in d.rows),
                "trace count",
            )
            sizes.append(len(d.rows))
    report.update(counts_matched=sum(sizes), protocol="pass")


def main(model, out):
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    print(out, flush=True)
    schema = json.dumps(TOOLS, ensure_ascii=True, separators=(",", ":")) + "\n"
    (out / "schemas.json").write_text(schema)
    report: Record = dict(
        status="blocked",
        schema_version=VERSION,
        schema_sha256=hashlib.sha256(schema.encode()).hexdigest(),
        **{f"M2-0{i}": "pending" for i in range(1, 5)},
    )
    runner = Runner(Path(".m1-cache"))
    report["containers"] = runner.metrics
    try:
        with runner.lock():
            report["negative_controls"] = phase1.controls()
            archive = runner.state / "phase2.tar"
            report["rootfs_sha256"] = build(archive)
            try:
                report["image_id"] = runner.prepare(archive)
            except (RuntimeError, OSError) as exc:
                report["blocker"] = str(exc)
                print(str(exc)[:600], flush=True)
            else:
                report["status"] = "fail"
                m1: Record = {}
                report["isolation"] = m1
                phase1.acceptance(runner, out, m1)
                scripted(runner, report)
                ensure(not runner.journal.exists(), "active sandbox")
        report["model_sha256"] = digest(model)
        report["driver_sha256"] = digest(Path("routes"))
        print("Running CPU protocol probes with canned results", flush=True)
        protocol_checks(out, model, report)
        if report.get("dispatch_checks") == "pass":
            report.update(status="pass", **{"M2-04": "pass"})
    except Exception as exc:
        report.update(status="fail", error=str(exc))
        print(repr(exc), flush=True)
    finally:
        (out / "tools.json").write_text(json.dumps(report, indent=2) + "\n")
        print(report["status"], out / "tools.json", flush=True)
    return {"blocked": 2, "fail": 1, "pass": 0}[report["status"]]
