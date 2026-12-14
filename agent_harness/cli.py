"""Public command line and production run/recovery handlers."""

import argparse
import json
import sys
import time
from collections.abc import Callable
from pathlib import Path

from .agent import (
    EXITS,
    report_for,
)
from .common import Record, encoded, ensure, sha
from .journal import recover, store
from .runtime import one, preflight, production_options, production_profile, source_hash
from .sandbox import Runner
from .schema import decode
from .snapshot import MAX_FILES, apply_patch, expand_tracked, path_ok, resolve_commit, snapshot


def execute(args: argparse.Namespace, root: Path) -> Record:
    if args.action == "apply":
        return apply_attempt(args)
    if args.action == "recover":
        target = Path(args.directory).resolve()
        return {**report_for(target), **recover(target, write_patch=not args.no_write)}
    if args.action == "run":
        ensure(not Path.cwd().is_relative_to(args.repo.resolve()), "use a separate source checkout")
        ensure(
            args.task.strip() and (args.check is None or args.check.strip()), "empty task or check"
        )
    rev, base, allowed, editable = selection(args)
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    print("Evidence", root, file=sys.stderr, flush=True)
    revision = source_hash()
    models = [args.model] if args.model else list(Path(".").glob("*.gguf"))
    ensure(len(models) == 1 and models[0].is_file(), "select a single GGUF with --model")
    model = models[0].resolve()
    runner = Runner(Path(".m1-cache"))
    with runner.lock():
        profile = preflight(runner, model, production=production_options(args))
        ensure(profile["source_revision"] == revision, "source changed since startup")
        config = dict(
            production_profile(runner, profile),
            allowed=allowed,
            editable=editable,
            check=args.check,
            commit=rev,
        )
        return one(root, "attempt", runner, model, base, args.task, config)


def emit(report: Record, machine: bool, details: Callable[[Record], None] | None = None) -> int:
    if machine:
        print(json.dumps(report, ensure_ascii=True, allow_nan=False))
    else:
        print(report["status"], ascii(report["stop_reason"]))
        if details is not None:
            details(report)
        if report.get("changed_paths"):
            print("Changed", ", ".join(report["changed_paths"]))
        if report.get("patch_path"):
            print("Patch", ascii(report["patch_path"]), report["patch_sha256"])
        if report.get("verification"):
            print("Check", json.dumps(report["verification"], ensure_ascii=True))
        if report.get("answer"):
            print("Agent", json.dumps(report["answer"], ensure_ascii=True))
        if "requests" in report:
            print("Requests", report["requests"], "Elapsed", round(report["elapsed_s"], 2), "s")
        print("Evidence", ascii(report["evidence_dir"]))
    return 0 if report["status"] == "pass" else EXITS[report["status"]]


def configure(parser: argparse.ArgumentParser, action: str) -> None:
    parser.set_defaults(handler=cli, parser=parser)
    parser.set_defaults(action=action)
    parser.add_argument("--json", action="store_true")
    if action == "recover":
        parser.add_argument("directory")
        parser.add_argument("--no-write", action="store_true")
    elif action == "apply":
        parser.add_argument("directory")
        parser.add_argument("--repo", type=Path, required=True)
        parser.add_argument("--check", action="store_true")
        parser.add_argument("--allow-unverified", action="store_true")
    else:
        parser.add_argument("--model", type=Path)
        parser.description = "Select at least one tracked input with --file or --read-only."
        parser.add_argument(
            "--routes",
            type=Path,
            default=Path("routes"),
            help="trusted routes executable (default ./routes)",
        )
        parser.add_argument(
            "--gpus",
            help="CUDA indices, e.g. 0 or 0,1 (default inherit visibility and let routes split)",
        )
        parser.add_argument(
            "--pins", type=Path, help="JSON file of required production hashes or runtime values"
        )
        parser.add_argument(
            "--sandbox-file-ops",
            action="store_true",
            help="also run edits and new file writes in Podman (automatic with --pins)",
        )
        parser.add_argument("--repo", type=Path, required=True)
        parser.add_argument("--commit", default="HEAD", help="HEAD or full current SHA")
        parser.add_argument("--task", required=True)
        for flag in ("dir", "glob", "read-only-dir", "read-only-glob"):
            parser.add_argument("--" + flag, action="append", default=[])
        for flag in ("file", "create", "read-only"):
            parser.add_argument(
                "--" + flag,
                action="append",
                metavar="PATH",
                help={
                    "file": "editable tracked input (repeatable)",
                    "read-only": "protected tracked input (repeatable)",
                    "create": "allowed new file (repeatable)",
                }[flag],
            )
        parser.add_argument("--check", help="operator-selected shell check in a fresh sandbox")


def cli(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    if args.action == "run" and not (
        args.file
        or args.read_only
        or args.dir
        or args.glob
        or args.read_only_dir
        or args.read_only_glob
    ):
        parser.error("provide at least one existing input with --file or --read-only")
    return emit(command_report(args, execute), args.json)


def command_report(
    args: argparse.Namespace,
    operation: Callable[[argparse.Namespace, Path], Record],
    on_error: Callable[[Path, Record], None] | None = None,
) -> Record:
    """Use the same exit policy and durable summaries for runs and fixture suites."""
    root = Path("evidence/M3") / str(time.time_ns())
    try:
        report = operation(args, root)
    except (Exception, KeyboardInterrupt) as exc:
        report = report_for(root)
        report.update(stop_reason=f"{type(exc).__name__}: {str(exc)[:700]}")
        if isinstance(exc, KeyboardInterrupt):
            report["status"] = "interrupted"
        if on_error is not None:
            on_error(root, report)
    if root.exists():
        store(root / "summary.json", report)
    return report


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(description="Local coding agent and diagnostics.")
    # Keep ordinary runs independent of campaign imports and historical assets.
    diagnostics = not args or args[0] not in {"run", "recover", "apply"}
    if diagnostics:
        from .benchmarks import commands as campaigns

        campaigns.global_options(parser)
    commands = parser.add_subparsers(dest="command", required=True)
    configure(
        commands.add_parser("run", help="Work on selected files in a clean Git checkout"), "run"
    )
    configure(
        commands.add_parser("recover", help="Recover the last confirmed snapshot from an attempt"),
        "recover",
    )
    configure(commands.add_parser("apply", help="Check or apply a reviewed attempt"), "apply")
    if diagnostics:
        campaigns.register(commands)
        return campaigns.dispatch(parser.parse_args(args), parser)
    parsed = parser.parse_args(args)
    return parsed.handler(parsed, parsed.parser)


def selection(args):
    rev = resolve_commit(args.repo, args.commit) if args.commit == "HEAD" else args.commit
    edit = set(args.file or []) | set(
        expand_tracked(
            args.repo, rev, dirs=getattr(args, "dir", ()), globs=getattr(args, "glob", ())
        )
    )
    protected = set(args.read_only or []) | set(
        expand_tracked(
            args.repo,
            rev,
            dirs=getattr(args, "read_only_dir", ()),
            globs=getattr(args, "read_only_glob", ()),
        )
    )
    added = set(args.create or [])
    inputs = edit | protected
    ensure(not (edit & protected or inputs & added), "overlapping file lists")
    ensure(len(inputs | added) <= MAX_FILES, "too many files")
    for dest in added:
        path_ok(dest)
        ensure(not (args.repo / dest).exists(), "create path already exists")
    return rev, snapshot(args.repo, rev, inputs), sorted(inputs | added), sorted(edit | added)


def apply_attempt(args):
    root = Path(args.directory).resolve()
    recovered = recover(root, write_patch=False)
    config = decode((root / "manifest.json").read_text())["config"]
    saved = decode((root / "result.json").read_text())
    status = recovered["status"]
    ensure(
        status == "verified" or (args.allow_unverified and status == "unverified"),
        "refusing attempt with status " + status,
    )
    ensure(
        saved["status"] == status
        and saved.get("teardown_complete") is True
        and saved.get("config_hash") == sha(encoded(config)),
        "inconsistent result or teardown",
    )
    ensure(set(recovered["changed_paths"]) <= set(config["editable"]), "outside edit scope")
    patch = root / "changes.patch"
    ensure(not patch.is_symlink() and patch.is_file(), "missing or linked patch")
    data = patch.read_bytes()
    ensure(
        data and sha(data) == saved.get("patch_sha256") == recovered["patch_sha256"],
        "patch digest mismatch",
    )
    apply_patch(args.repo, config["commit"], config["initial"], data, args.check)
    return dict(
        recovered, status="pass", stop_reason="patch checked" if args.check else "patch applied"
    )
