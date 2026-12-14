"""Single-feature treatments. All model-visible checks come from this public registry."""

from .common import Tree, encoded, ensure, sha
from .journal import recover
from .output import clip, page
from .schema import INDEX, Reject
from .tools import Session, expected_tree

ARMS = {
    "5A": None,
    "5B": "verify_on_stop",
    "5C": "scope_guidance",
    "5D": "named_checks",
    "5E": "finish_hint",
    "5F.1": "workspace_notes",
    "5F.2": "context_rebuild",
}
NOTE = ".agent_notes.md"
TESTS = {
    "P1": "python3 -B -c 'import page'",
    "P2": "python3 -B test_public.py",
    "P3": "python3 -B test_public.py",
    "P4": "bash run.sh",
    "R1": "mkdir -p target && rustc --edition=2021 --crate-type lib first.rs -o target/libfirst.rlib",
    "R2": "mkdir -p target && rustc --edition=2021 public.rs -o target/test && ./target/test",
    "R3": "mkdir -p target && rustc --edition=2021 src/main.rs -o target/app",
    "R4": "bash test.sh",
}


def prompt(task, config):
    if config.get("share_check"):
        task += "\nVerification command (runs independently after stop): " + config["check"]
    flag = config.get("feature")
    if flag == "code_mode":
        return (
            task + "\nTools callable inside run_script (use search_tools for parameters):\n" + INDEX
        )
    if flag == "workspace_notes":
        return (
            task
            + " Optional private scratchpad: read_file, write_file and edit_file on .agent_notes.md (4096 bytes). Excluded from the patch."
        )
    if flag != "scope_guidance":
        return task

    def names(paths):
        parts = sorted(paths)
        text = ", ".join(parts)
        return (
            (text or "none")
            if len(text) <= 320
            else "list too long; use only files named in the task"
        )

    block = (
        "Editable: "
        + names(config["editable"])
        + ". Read only: "
        + names(set(config["allowed"]) - set(config["editable"]))
        + ". Use target/ for disposable build output. Do not create other workspace files. Public check: "
        + TESTS[config["fixture"]]
    )
    ensure(len(block) <= 1024, "oversized public manifest")
    return task + "\n" + block


class NotesSession(Session):
    """The virtual file never joins the sandbox or the export allowlist."""

    note = None
    virtual_notes = True

    def close(self):
        self.note = None
        super().close()

    def execute(self, tool, args):
        if tool == "bash" or args.get("path") != NOTE:
            return super().execute(tool, args)
        self.command_timeout(args)
        workspace: Tree = {} if self.note is None else {NOTE: [False, self.note]}
        changed, row = expected_tree(workspace, tool, args)
        if tool == "read_file":
            return page(self.note, args, self.counter), self._tree
        if len(changed[NOTE][1].encode()) > 4096:
            raise Reject("note_size", "Scratchpad limit is 4096 UTF-8 bytes.")
        self.note = changed[NOTE][1]
        return clip(row, self.counter), self._tree


def public_check(runner, tree, key, deadline, clock, number, journal, row, counter):
    command = TESTS.get(key)
    left = int(deadline - clock())
    if not command or left < 1:
        return row
    start = clock()
    r, after = runner.run(
        tree,
        set(tree),
        ["/usr/bin/bash", "--noprofile", "--norc", "-o", "pipefail", "-c", command],
        timeout=min(60, left),
    )
    check = {
        "status": "timeout"
        if r["timeout"]
        else ("pass" if r["code"] == 0 and after == tree else "fail"),
        "exit": r["code"],
    }
    journal.event("public_check", request=number, us=round((clock() - start) * 1e6), **check)
    output = "\n".join(s for s in (r["stdout"], r["stderr"]) if s)
    if after != tree:
        output = "Check wrote to workspace. Changes discarded.\n" + output
    text = output[:1000] + "…" + output[-1000:] if len(output) > 2000 else output
    return clip(
        dict(
            row,
            public_check=check,
            content="Public check:\n" + text + "\nEdit:\n" + row["content"],
            truncated=bool(row["truncated"] or r["omitted"] or len(output) > 2000),
        ),
        counter,
    )


class Reminder:
    def __init__(self):
        self.since = None
        self.sent = False

    def observe(self, changed):
        if changed:
            self.since = 0
        elif self.since is not None:
            self.since += 1
            if self.since == 6 and not self.sent:
                self.sent = True
                return True
        return False


def rebuild(messages, count, target):
    """Only completed pairs are replaceable. Preserve all user messages and the last six pairs."""
    buf = list(messages)
    indices = [i for i, m in enumerate(buf) if m["role"] == "tool"]
    for i in indices:
        calls = buf[i - 1].get("tool_calls") if i else None
        ensure(
            i > 0
            and buf[i - 1]["role"] == "assistant"
            and isinstance(calls, list)
            and len(calls) == 1
            and isinstance(calls[0], dict)
            and "id" in calls[0]
            and calls[0]["id"] == buf[i].get("tool_call_id"),
            "unpaired history",
        )
    old = indices[:-6]
    stubs = {}
    for i in old:
        text = buf[i]["content"]
        stub = "[old result " + sha(text.encode())[:12] + "]"
        if len(text) > max(128, len(stub)):
            stubs[i] = dict(buf[i], content=stub)

    # Search the ordered reductions: stub oldest first, then drop whole pairs.
    keys = list(stubs)

    def candidate(n):
        replacements = set(keys[:n])
        removed = {j for i in old[: max(0, n - len(keys))] for j in (i - 1, i)}
        return [stubs[i] if i in replacements else m for i, m in enumerate(buf) if i not in removed]

    if not old:
        return buf
    # Zero reductions is a valid answer when the original history already fits.
    lo, hi = -1, len(keys) + len(old)
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if count(candidate(mid)) <= target:
            hi = mid
        else:
            lo = mid
    return candidate(hi)


def safe_reason(status, reason):
    return status in ("stalled", "context_limit") or (status, reason) in {
        ("budget_exhausted", "generation request limit"),
        ("failed_checks", "shell workspace violated snapshot policy"),
    }


def verification_window(left):
    return min(60, left - 2) if left >= 5 else 0


def finalize_stop(stop, out, runner, journal, report, config, initial, deadline, clock, verifier):
    """Run the verifier once on a confirmed checkpoint, within the original timer."""
    report.update(status=stop.status, stop_reason=str(stop))
    if config.get("feature") != "verify_on_stop":
        return
    if not safe_reason(stop.status, str(stop)):
        report["skip"] = "ineligible stop"
        return
    if journal.pending or runner.journal.exists():
        report["skip"] = "unconfirmed cleanup"
        return
    if initial == journal.tree:
        report["skip"] = "empty patch"
        return
    if not (config.get("fixture") or config.get("check")):
        report["skip"] = "no grader"
        return
    if not verification_window(deadline - clock()):
        report["skip"] = "deadline margin"
        return
    saved = recover(out, write_patch=False)
    ensure(
        saved["status"] == "interrupted" and not saved["unconfirmed_checkpoints"], "unsafe recovery"
    )
    from .journal import patch_info

    report.update(patch_info(out, initial, journal.tree, config["allowed"]))
    ensure(
        report["patch_sha256"] and saved["patch_sha256"] == report["patch_sha256"],
        "checkpoint mismatch",
    )
    start = clock()
    window = verification_window(deadline - start)
    if not window:
        report["skip"] = "deadline margin"
        return
    report["early_check"] = True
    journal.event(
        "early_check",
        checkpoint=sha(encoded(journal.tree)),
        patch=report["patch_sha256"],
        remaining_s=deadline - start,
        limit_s=window,
    )
    verdict = verifier(runner, initial, journal.tree, report, config, start + window, clock)
    report["timing_s"]["verification"] = clock() - start
    report["verification"] = verdict
    if verdict["status"] == "infrastructure_error" or runner.journal.exists():
        raise RuntimeError("early verification infrastructure failure")
    if verdict["status"] == "verified":
        ensure(verdict.get("patch_sha256") == report["patch_sha256"], "verdict digest mismatch")
        if clock() < start + window:
            report.update(status="verified", stop_reason="confirmed patch passed at early stop")
        else:
            report["skip"] = "check window elapsed"
