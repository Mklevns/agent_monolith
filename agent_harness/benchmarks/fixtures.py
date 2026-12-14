"""Fixed, trusted P1/R1 inputs. Production repository code never runs on the host."""

import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from ..common import ensure
from ..snapshot import commit, export, git, init, manifest, materialize, read_tree, snapshot

CASES = {
    "P1": (
        "page.py",
        """def page(items, index, size):
    start = index * size
    return items[start:start + size - 1]
""",
        ("size - 1", "size"),
        """from page import page
values = list(range(5))
assert page(values, 0, 2) == [0, 1], "P1: first boundary"
assert page(values, 1, 2) == [2, 3]
assert page(values, 2, 2) == [4]
assert page(values, 3, 2) == []
print("P1 OK")
""",
        ["/usr/bin/python3", "-B", "check.py"],
        "P1: first boundary",
    ),
    "R1": (
        "first.rs",
        """pub fn first(xs: &[i32]) -> Option<i32> {
    Some(xs[0])
}
""",
        ("Some(xs[0])", "xs.first().copied()"),
        """mod first;
fn main() {
    assert_eq!(first::first(&[]), None);
    assert_eq!(first::first(&[7, 2]), Some(7));
    println!("R1 OK");
}
""",
        [
            "/usr/bin/bash",
            "--noprofile",
            "--norc",
            "-c",
            "/usr/bin/rustc --edition=2021 check.rs -o ./target/check && ./target/check",
        ],
        "index out of bounds",
    ),
}


def fixtures(out, runner=None):
    report = {}
    for key, (name, src, change, check, argv, expected) in CASES.items():
        with TemporaryDirectory() as td:
            repo = Path(td)
            init(repo)
            materialize(repo, {name: [False, src]})
            rev = commit(repo)
            start = snapshot(repo, rev, {name})
            fixed = {name: [False, src.replace(*change)]}
            patch = export(start, fixed, {name})
            (out / (key + ".patch")).write_bytes(patch)
            report[key] = {"commit": rev, "before": manifest(start), "after": manifest(fixed)}
            for state in ("broken", "fixed"):
                with TemporaryDirectory() as temp:
                    clean = Path(temp)
                    init(clean)
                    materialize(clean, start)
                    if state == "fixed":
                        git(clean, "apply", "-", data=patch)
                    tree = read_tree(clean, {name})
                    ensure(tree == (start if state == "broken" else fixed), "patch mismatch")
                    testname = "check.py" if key == "P1" else "check.rs"
                    tree[testname] = [False, check]
                    if runner:
                        cmd = argv if key == "P1" else [*argv[:-1], "mkdir target && " + argv[-1]]
                        r, after = runner.run(tree, set(tree), cmd, timeout=30)
                        ensure(
                            not r["timeout"] and after == tree, "test timeout or fixture changes"
                        )
                    else:
                        # Only these exact built-in test strings and sources reach this path.
                        materialize(clean, {testname: tree[testname]})
                        (clean / "target").mkdir()
                        p = subprocess.run(
                            argv,
                            cwd=clean,
                            env={"PATH": "/usr/bin:/bin", "HOME": temp, "TMPDIR": temp},
                            capture_output=True,
                            text=True,
                            timeout=30,
                        )
                        r = dict(code=p.returncode, stdout=p.stdout, stderr=p.stderr)
                    if state == "broken":
                        ensure(
                            r["code"] != 0 and expected in r["stderr"], "wrong failure: " + repr(r)
                        )
                    else:
                        ensure(
                            r["code"] == 0 and r["stdout"].strip() == key + " OK",
                            "reference failed: " + repr(r),
                        )
                    report[key][state] = r
            ensure(snapshot(repo, rev, {name}) == start, "source changed")
    return report


BEFORE = {
    "removed.txt": [False, "remove me\n"],
    "task.py": [False, "print(0)\n"],
    "run": [False, "echo ok\n"],
}
AFTER = {
    "src/new.txt": [False, "new\n"],
    "task.py": [False, "print(1)\n"],
    "run": [True, "echo ok\n"],
}


def roundtrip(out, runner=None):
    with TemporaryDirectory() as td:
        repo = Path(td)
        init(repo)
        materialize(repo, BEFORE)
        rev = commit(repo)
        before = snapshot(repo, rev, set(BEFORE))
        allowed = set(BEFORE) | set(AFTER)
        if runner:
            code = """from pathlib import Path
Path('removed.txt').unlink()
Path('src').mkdir()
Path('src/new.txt').write_text('new\\n')
Path('task.py').write_text('print(1)\\n')
Path('run').chmod(0o755)
"""
            r, after = runner.run(before, allowed, ["/usr/bin/python3", "-I", "-c", code])
            ensure(r["code"] == 0 and after == AFTER, "sandbox change mismatch")
            r, recovered = runner.run(after, allowed, ["/usr/bin/true"])
            ensure(r["code"] == 0 and recovered == after, "state did not persist")
        else:
            after = AFTER
        (out / "sample.patch").write_bytes(export(before, after, allowed))
        ensure(snapshot(repo, rev, set(BEFORE)) == before, "source changed")
        return dict(
            commit=rev, before=manifest(before), after=manifest(after), source_unchanged=True
        )
