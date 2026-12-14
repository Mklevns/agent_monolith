"""Offline qualification diagnostics. Candidate code runs only in Podman."""

import json
import time

from .. import runtime
from ..common import encoded, ensure, sha
from ..interventions import TESTS, public_check, rebuild
from ..journal import patch_info, store
from ..output import fits, result
from ..tools import Session
from . import benchmark as b
from . import qualification as q
from .phase2 import choice
from .probes import request, scripted, user
from .replay5 import OLD, csv_regression


def long_replay(driver):
    history = [user("Inspect only these logs. Keep all constraints. Reply OK.")]
    traces = []

    def count(buf):
        return driver("count", request(buf, 1))["input_tokens"]

    def sample(buf, kind):
        n = count(buf)
        resp = driver("chat", request(buf, 1))
        ensure(resp["usage"]["prompt_tokens"] == n, "replay count")
        traces.append(
            dict(
                kind=kind,
                input=n,
                **{k: resp["timings"][k] for k in ("prompt_n", "prompt_ms", "cache_n")},
            )
        )

    for i in range(30):
        msg = scripted(0)
        key = f"call_{i}"
        msg["tool_calls"][0]["id"] = key
        history.extend(
            [msg, dict(role="tool", tool_call_id=key, content=f"line {i} " + "error stack " * 350)]
        )
        if i in (14, 29):
            sample(history, "ordinary")
            new = rebuild(history, count, 8000)
            ensure(
                8000 >= count(new)
                and history[-12:] == new[-12:]
                and history[0] == new[0]
                and encoded(new) == encoded(rebuild(history, count, 8000)),
                "rebuild drift",
            )
            sample(new, "rebuild")
            history = new
    return traces


def probes(root, model):
    runner = q.Runner(q.ROOT)
    report = {}
    with runner.lock():
        profile = q.profile(runner, model, q.load(root / "qualification.json")["image"])
        report["P2"] = csv_regression(runner)

        class Recorder:
            def event(self, name, **kw):
                report.setdefault("hooks", []).append(kw)

        for key in ("R3", "R4"):
            c = b.development(key)
            tree = b.tree({**c["base"], **c["fix"]})
            if key == "R3":
                archive = OLD / "attempts" / "R3-2"
                digest = next(
                    x["tree"]
                    for x in reversed(
                        list(map(json.loads, (archive / "events.jsonl").read_text().splitlines()))
                    )
                    if x["kind"] == "outcome"
                )
                tree = q.load(archive / "trees" / digest)
                ensure(sha(encoded(tree)) == digest, "R3 snapshot")
            row = public_check(
                runner,
                tree,
                key,
                time.monotonic() + 60,
                time.monotonic,
                1,
                Recorder(),
                result(),
                len,
            )
            ensure(
                fits(row, len)
                and row["public_check"]["status"] == ("fail" if key == "R3" else "pass"),
                f"Rust hook {key}: {row}",
            )
            if key == "R3":
                ensure("E0277" in row["content"], "missing compiler feedback")
        report["public"] = {}
        for key in b.DEV:
            c = b.development(key)
            fixed = b.tree({**c["base"], **c["fix"]})
            for cmd in sorted(set(filter(None, [TESTS[key], c["public"]]))):
                r, after = runner.run(fixed, set(fixed), ["/usr/bin/bash", "-c", cmd], timeout=60)
                ensure(
                    not r["code"] and not r["timeout"] and after == fixed,
                    f"{key} public {r['stderr'][:500]}",
                )
                report["public"].setdefault(key, []).append(dict(command=cmd, seconds=r["seconds"]))
        c = b.development("P1")
        base = b.tree(c["base"])
        session = Session(runner, base, set(base), deadline=time.monotonic() + 60)
        try:
            row = json.loads(
                session.dispatch(choice(1, "bash", command="sed -i 's/size - 1/size/' page.py"))
            )
            ensure(row["status"] == "ok", "bash-only")
            candidate = session.tree
        finally:
            session.close()
        info = patch_info(root, base, candidate, set(base), "bash-only.patch")
        report["bash_only"] = b.grade(
            runner,
            base,
            candidate,
            info,
            dict(fixture="P1", fixture_hash=sha(encoded(c))),
            time.monotonic() + 60,
        )
        ensure(report["bash_only"]["status"] == "verified", "bash verification")
        with runtime.fresh_model(root, "long", model, time.monotonic() + 180, profile) as driver:
            report["long"] = long_replay(driver)
        ensure(not runner.journal.exists(), "sandbox cleanup")
    store(root / "stress.json", report)
    return report
