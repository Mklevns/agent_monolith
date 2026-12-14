"""Grade the exported bytes in a fresh tree. Candidate code only runs in Podman."""

import time
from pathlib import Path
from tempfile import TemporaryDirectory

from .common import sha
from .snapshot import git, init, materialize, read_tree


def applied(base, patch, expected, allowed):
    with TemporaryDirectory() as td:
        root = Path(td)
        init(root)
        materialize(root, base)
        git(root, "apply", "--whitespace=nowarn", "-", data=patch)
        result = read_tree(root, allowed)
        if result != expected:
            raise ValueError("reapplied patch differs from accepted snapshot")
        return result


def grade(runner, base, expected, info, config, deadline, clock=time.monotonic):
    fixture, check = config.get("fixture"), config.get("check")
    if not info["patch_path"]:
        return dict(
            status="failed_checks" if fixture or check else "unverified", reason="empty patch"
        )
    patch = Path(info["patch_path"]).read_bytes()
    if sha(patch) != info["patch_sha256"]:
        raise ValueError("patch digest mismatch")
    tree = applied(base, patch, expected, set(config["allowed"]))
    if set(info["changed_paths"]) - set(config["editable"]):
        return dict(status="failed_checks", reason="protected path changed")
    if fixture:
        from .benchmarks.fixtures import CASES

        name, _, _, harness, argv, _ = CASES[fixture]
        if set(tree) != {name} or tree[name][0] != base[name][0]:
            return dict(status="failed_checks", reason="fixture file removed or mode changed")
        tree["check.py" if fixture == "P1" else "check.rs"] = [False, harness]
        if fixture == "R1":
            argv = [*argv[:-1], "mkdir target && " + argv[-1]]
    elif check:
        argv = ["/usr/bin/bash", "--noprofile", "--norc", "-o", "pipefail", "-c", check]
    else:
        return dict(status="unverified", reason="no operator check")
    timeout = min(60, int(deadline - clock()))
    if timeout < 1:
        return dict(status="budget_exhausted", reason="no verification time")
    r, after = runner.run(tree, set(tree), argv, timeout=timeout)
    ok = (
        r["code"] == 0
        and after == tree
        and not r["timeout"]
        and (not fixture or (not r["omitted"] and r["stdout"].strip() == fixture + " OK"))
    )
    status = "verified" if ok else "failed_checks"
    if clock() >= deadline:
        status = "budget_exhausted"
    return dict(
        status=status,
        reason="independent check " + status,
        command=argv,
        exit_code=r["code"],
        timeout=r["timeout"],
        seconds=r["seconds"],
        patch_sha256=info["patch_sha256"],
        stdout=r["stdout"][-1600:],
        stderr=r["stderr"][-1600:],
        unchanged=(after == tree),
    )
