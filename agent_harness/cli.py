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
from .common import Record, ensure
from .journal import recover, store
from .runtime import one, preflight, production_options, production_profile, source_hash
from .sandbox import Runner
from .snapshot import path_ok, snapshot


def execute(args: argparse.Namespace, root: Path) -> Record:
    if args.action == "recover":
        target = Path(args.directory).resolve()
        return {**report_for(target), **recover(target)}
    if args.action == "run":
        ensure(not Path.cwd().is_relative_to(args.repo.resolve()), "use a separate source checkout")
        ensure(
            args.task.strip() and (args.check is None or args.check.strip()), "empty task or check"
        )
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
        inputs = set(args.file or []) | set(args.read_only or [])
        added = set(args.create or [])
        ensure(
            not (set(args.file or []) & set(args.read_only or []) or inputs & added),
            "overlapping file lists",
        )
        for dest in added:
            path_ok(dest)
            ensure(not (args.repo / dest).exists(), "create path already exists")
        base = snapshot(args.repo, args.commit, inputs)
        config = dict(
            production_profile(runner, profile),
            allowed=sorted(inputs | added),
            editable=sorted(set(args.file or []) | added),
            check=args.check,
            commit=args.commit,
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
        parser.add_argument("--commit", required=True, help="full 40-hex SHA of HEAD")
        parser.add_argument("--task", required=True)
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
    if args.action == "run" and not (args.file or args.read_only):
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
    diagnostics = not args or args[0] not in {"run", "recover"}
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
    if diagnostics:
        campaigns.register(commands)
        return campaigns.dispatch(parser.parse_args(args), parser)
    parsed = parser.parse_args(args)
    return parsed.handler(parsed, parsed.parser)
