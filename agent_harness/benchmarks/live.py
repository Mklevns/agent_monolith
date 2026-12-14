"""Phase 0 HTTP smoke test. Never starts a second copy of the weights."""

import hashlib
import http.client
import json
from pathlib import Path

from ..common import Record
from ..schema import decode
from .probes import protocol
from .sweep import memory_stats, monitor

MAX_RESPONSE = 4 * 1024**2


def call(path, body=None):
    client = http.client.HTTPConnection("127.0.0.1", 8080, timeout=120)
    try:
        client.request(
            "GET" if body is None else "POST",
            path,
            None if body is None else json.dumps(body),
            {"Content-Type": "application/json"},
        )
        response = client.getresponse()
        if response.status != 200:
            raise RuntimeError(f"{path} returned HTTP {response.status}")
        raw = response.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE:
            raise ValueError("HTTP response exceeds 4 MiB")
        if response.length:
            raise ValueError("truncated HTTP response")
        return decode(raw.decode("utf-8"))
    finally:
        client.close()


class Live:
    def __init__(self, out, ctx):
        self.out, self.ctx = out, ctx
        self.rows = []
        self.pending = None

    def __call__(self, op, body):
        if op == "count":
            value = call("/v1/chat/completions/input_tokens", body)
            n = value["input_tokens"]
            if type(n) is not int or n < 0 or n + body["max_tokens"] + 512 > self.ctx:
                raise ValueError("Unsafe preflight count")
            self.pending = json.dumps(body, sort_keys=True)
            return value
        if op != "chat" or self.pending != json.dumps(body, sort_keys=True):
            raise ValueError("Missing or mismatched preflight")
        self.pending = None
        return call("/v1/chat/completions", body)

    def record(self, row):
        self.rows.append(row)
        with (self.out / "replay.jsonl").open("a") as f:
            f.write(json.dumps(row) + "\n")
        if row["actual"] != row["preflight"]:
            raise ValueError("Server count mismatch")


def check(out, model):
    report: Record = dict(
        action="live",
        endpoint="http://127.0.0.1:8080",
        status="blocked",
        selected_ctx=None,
        tool_executions=0,
        scope="HTTP protocol only",
    )
    try:
        if call("/health").get("status") != "ok":
            raise RuntimeError("Server not ready")
        props = call("/props")
        ctx = int(props["default_generation_settings"]["n_ctx"])
        name = Path(props["model_path"]).name
        report.update(
            model=name,
            context_per_slot=ctx,
            slots=props["total_slots"],
            build=props.get("build_info"),
            template_sha256=hashlib.sha256(props["chat_template"].encode()).hexdigest(),
        )
        if name != model.name:
            raise RuntimeError("Loaded model filename differs from selected GGUF")
        print(f"Testing {name}, {ctx} tokens per slot, {report['slots']} slots", flush=True)
        driver = Live(out, ctx)
        with monitor(out) as samples:
            report.update(protocol(driver))
        try:
            report["device_wide_MiB"] = memory_stats(samples)
        except ValueError:
            report["device_wide_MiB"] = None
        report.update(
            counts_matched=len(driver.rows),
            status="pass" if report["passed_cases"] == list(range(5)) else "fail",
        )
    except (
        RuntimeError,
        OSError,
        http.client.HTTPException,
        ValueError,
        KeyError,
        TypeError,
    ) as exc:
        report["reason"] = str(exc)
        if isinstance(exc, ValueError):
            report["status"] = "fail"
    (out / "profile.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))
    return {"pass": 0, "fail": 1, "blocked": 2}[report["status"]]
