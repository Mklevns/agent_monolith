"""Measurement and decision logic for a single-slot CUDA profile."""

import json
import threading
import time
from contextlib import contextmanager
from hashlib import sha256

from ..common import MODEL_FAILURE, Record
from ..doctor import gpu_memory
from ..driver import launch
from .probes import measure, protocol, replay, request, user

SIZES = (16384, 32768, 65536)


def summarize(rows):
    summary: Record = {
        "counts_match": bool(rows) and all(r["preflight"] == r["actual"] for r in rows),
        "requests": len(rows),
    }
    for run in ("same", "edit"):
        trace = [r for r in rows if r["run"] == run]
        if len(trace) != 20:
            continue

        def total(key):
            return sum(x[key] for x in trace) if all(x[key] is not None for x in trace) else None

        summary[run] = dict(
            cached=total("cache_n"),
            evaluated=total("prompt_n"),
            prefill_ms=total("prompt_ms"),
            cold=trace[0]["cache_n"] in (None, 0),
            turn11={k: trace[10][k] for k in ("prompt_n", "cache_n", "prompt_ms")},
        )
    return summary


def trial(server, ctx, i):
    # One extra token of repeating padding should add approximately one input token.
    markers = [sha256(f"{ctx}/{i}/{j}".encode()).hexdigest()[:10] for j in range(2)]
    target = ctx - 2048 - 512
    n = target - 800
    for _ in range(10):
        body = request(
            [
                user(
                    "Copy the two boundary IDs in order, separated by a space. "
                    "Ignore padding. First ID "
                    + markers[0]
                    + "\n"
                    + " x" * n
                    + "\nLast ID "
                    + markers[1]
                )
            ],
            2048,
        )
        body.update(tool_choice="none", stop=["\n"])
        size = server("count", body)["input_tokens"]
        if target - 8 <= size <= target:
            break
        n += target - size
    else:
        raise RuntimeError("unable to size input safely")
    r = measure(server, f"limit-{i}", body)
    answer = r["response"]["message"].get("content") or ""
    return (
        r["actual"] == size
        and r["response"]["finish_reason"] == "stop"
        and answer.strip() == " ".join(markers)
    )


@contextmanager
def monitor(out):
    samples = []
    done = threading.Event()

    def sample():
        while not done.is_set():
            samples.append(dict(time=time.time(), cards=gpu_memory()))
            done.wait(0.25)

    thread = threading.Thread(target=sample)
    thread.start()
    try:
        yield samples
    finally:
        done.set()
        thread.join()
        (out / "gpu.json").write_text(json.dumps(samples))


def memory_stats(samples):
    if not samples or any(set(s["cards"]) != {"0", "1"} for s in samples):
        raise ValueError("incomplete per-device telemetry")
    return {
        idx: dict(
            peak_used=max(s["cards"][idx]["used"] for s in samples),
            min_free=min(s["cards"][idx]["free"] for s in samples),
            increase=max(s["cards"][idx]["used"] for s in samples)
            - samples[0]["cards"][idx]["used"],
        )
        for idx in ("0", "1")
    }


def bench(out, model, ctx, gpu):
    info = {"ctx": ctx, "trials": []}
    for name in (["limits"] if gpu else []) + ["protocol", "same", "edit"]:
        with launch(out, name, model, ctx, gpu) as d:
            props = d("props", {})
            if props["total_slots"] != 1 or props["default_generation_settings"]["n_ctx"] != ctx:
                raise ValueError("slot configuration mismatch")
            info.update(
                flags=d.flags,
                slots=1,
                chat_template=sha256(props["chat_template"].encode()).hexdigest(),
            )
            if name == "limits":
                info["trials"] = [trial(d, ctx, i) for i in range(3)]
            elif name == "protocol":
                info.update(protocol(d))
            else:
                replay(d, name == "edit")
        log = (out / (name + ".log")).read_text()
        if MODEL_FAILURE.search(log):
            raise RuntimeError("possible OOM or truncation, inspect logs")
    rows = [json.loads(s) for s in (out / "replay.jsonl").read_text().splitlines()]
    info.update(summarize(rows))
    (out / "details.json").write_text(json.dumps(info, indent=2))
    return info


def sweep(out, model):
    results = {}
    for ctx in SIZES:
        sub = out / str(ctx)
        sub.mkdir()
        try:
            with monitor(sub) as samples:
                result = bench(sub, model, ctx, True)
            stats = memory_stats(samples)
            result["gpu_MiB"] = stats
            result["pass"] = (
                all(s["min_free"] >= 1024 and s["increase"] > 1024 for s in stats.values())
                and result["trials"] == [True] * 3
                and result["counts_match"]
                and result["passed_cases"] == list(range(5))
                and result["same"]["cold"]
                and result["edit"]["cold"]
            )
        except Exception as e:
            result = {"pass": False, "error": str(e)}
        results[ctx] = result
        (out / "sweep.json").write_text(json.dumps(results, indent=2))
    return results
