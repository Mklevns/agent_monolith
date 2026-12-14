"""Model qualification, lifecycle and single-attempt execution."""

import hashlib
import json
import re
import struct
import tarfile
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from .agent import (
    CTX,
    GENERATE,
    MARGIN,
    MAX_REQUESTS,
    RESULT,
    SECONDS,
    Deadline,
    attempt,
    finish_report,
    report_for,
    wall_timer,
)
from .cache import load_cache, remember
from .common import MODEL_FAILURE, Record, digest, encoded, ensure, sha
from .doctor import gpu_memory
from .driver import flags_for, launch
from .gguf import special_tokens
from .http_driver import HttpDriver, address
from .image import build
from .journal import recover, store, sync_dir
from .prompt import SYSTEM, request, user
from .schema import TOOLS, VERSION, decode
from .snapshot import manifest


def source_hash() -> str:
    package = Path(__file__).resolve().parent
    files = {
        "agent_harness/" + p.relative_to(package).as_posix(): digest(p)
        for p in sorted(package.rglob("*.py"))
    }
    for name in ("routes.cpp", "build.sh"):
        if (package.parent / name).is_file():
            files[name] = digest(package.parent / name)
    return sha(encoded(files))


def load_pins(path: Path | None) -> Record:
    if path is None:
        return {}
    pins = decode(path.read_text(encoding="utf-8"))
    ensure(type(pins) is dict and pins, "expected nonempty JSON pin object")
    for key, value in pins.items():
        if key == "build":
            valid = isinstance(value, str) and bool(value.strip())
        elif key == "empty_tokens":
            valid = type(value) is int and value > 0
        else:
            valid = (
                (
                    key
                    in {
                        "driver_sha256",
                        "rootfs_sha256",
                        "model_sha256",
                        "schema_sha256",
                        "template_sha256",
                    }
                )
                and isinstance(value, str)
                and re.fullmatch("[0-9a-f]{64}", value) is not None
            )
        ensure(valid, "unknown or invalid pin: " + key)
    return pins


def check_pins(actual: Record, pins: Record) -> None:
    for key, value in pins.items():
        ensure(actual.get(key) == value, "pin mismatch: " + key)


LIMITS = {
    "ctx": (4096, 131072, CTX),
    "max_requests": (1, 200, MAX_REQUESTS),
    "timeout": (30, 7200, SECONDS),
    "max_tokens": (256, 8192, GENERATE),
    "threads": (1, 128, 8),
}


def budgets(args):
    values = {}
    for key, (low, high, default) in LIMITS.items():
        value = getattr(args, key, default)
        ensure(
            type(value) is int and low <= value <= high,
            f"--{key.replace('_', '-')} must be {low}..{high}",
        )
        values[key] = value
    ensure(
        values["ctx"] > values["max_tokens"] + MARGIN + RESULT + 512,
        "context too small for generation and reserves",
    )
    return values


def production_options(args):
    devices = getattr(args, "gpus", None)
    ids = [] if devices is None else devices.split(",")
    if devices is not None:
        ensure(
            all(re.fullmatch("0|[1-9][0-9]*", i) for i in ids) and len(set(ids)) == len(ids),
            "--gpus requires distinct comma-separated CUDA indices",
        )
    endpoint = getattr(args, "endpoint", None)
    pins = load_pins(getattr(args, "pins", None))
    if endpoint is not None:
        address(endpoint)
        ensure(
            devices is None and getattr(args, "routes", Path("routes")) == Path("routes"),
            "--endpoint cannot set --gpus or custom --routes",
        )
        ensure(
            not ({"model_sha256", "driver_sha256"} & pins.keys()),
            "endpoint cannot attest model or driver file hashes",
        )
        ensure(getattr(args, "threads", 8) == 8, "server controls threads in endpoint mode")
    routes = getattr(args, "routes", Path("routes")).resolve()
    ensure(
        endpoint is not None or not routes.is_relative_to(args.repo.resolve()),
        "use a trusted driver outside the target checkout",
    )
    return dict(
        **budgets(args),
        routes=None if endpoint else str(routes),
        endpoint=endpoint,
        devices=devices,
        split=len(ids),
        sandbox_file_ops=bool(
            getattr(args, "sandbox_file_ops", False) or getattr(args, "pins", None)
        ),
        rebuild_image=getattr(args, "rebuild_image", False),
        pins=pins,
    )


def file_identity(path):
    st = path.stat()
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def cached_model_digest(state, model, identity, *, force_hash):
    path = state / "model_hashes.json"
    key = str(model.resolve())
    cache = {} if force_hash else load_cache(path)
    entry = cache.get(key)
    checksum = None
    if isinstance(entry, dict) and entry.get("identity") == identity:
        checksum = entry.get("sha256")
    if not isinstance(checksum, str) or not re.fullmatch("[0-9a-f]{64}", checksum):
        checksum = digest(model)
    ensure(identity == file_identity(model), "model changed during hashing")
    if not force_hash:
        remember(path, cache, key, dict(identity=identity, sha256=checksum), 32)
    return checksum


def helper_digests() -> dict[str, str]:
    package = Path(__file__).resolve().parent
    return {name: digest(package / name) for name in ("inside.py", "tool_helper.py")}


def archive_helpers_stale(archive: Path, archive_sha: str, expected: dict[str, str]) -> bool:
    marker = archive.with_suffix(".helpers.json")
    if marker.is_file():
        try:
            recorded = decode(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            recorded = None
        if isinstance(recorded, dict) and recorded.get("archive_sha256") == archive_sha:
            return recorded.get("helpers") != expected
    try:
        with tarfile.open(archive, "r:") as tar:
            for name, expected_sha in expected.items():
                info = tar.getmember("opt/" + name)
                if not info.isfile():
                    return True
                member = tar.extractfile(info)
                if member is None:
                    return True
                checksum = hashlib.sha256()
                with member:
                    while chunk := member.read(65536):
                        checksum.update(chunk)
                if checksum.hexdigest() != expected_sha:
                    return True
            # tarfile tolerates a missing end marker after the last good entry.
            # A partial build can still contain both helpers near the start.
            tar.fileobj.seek(tar.offset)
            if tar.fileobj.read(1024) != bytes(1024):
                return True
    except (OSError, EOFError, KeyError, tarfile.TarError):
        return True
    store(marker, dict(archive_sha256=archive_sha, helpers=expected))
    return False


def rebuild_image(archive: Path, pin=None):
    helpers = helper_digests()
    with TemporaryDirectory(dir=archive.parent) as directory:
        staged = Path(directory) / archive.name
        checksum = build(staged)
        ensure(pin is None or checksum == pin, "pin mismatch: rootfs_sha256")
        staged.replace(archive)
        sync_dir(archive.parent)
    store(archive.with_suffix(".helpers.json"), dict(archive_sha256=checksum, helpers=helpers))
    return checksum


def ensure_archive(archive: Path, *, allow_rebuild: bool) -> str:
    if archive.exists():
        archive_sha = digest(archive)
        if not allow_rebuild:
            return archive_sha
        expected = helper_digests()
        if not archive_helpers_stale(archive, archive_sha, expected):
            return archive_sha
    else:
        expected = helper_digests()
    archive_sha = build(archive)
    store(archive.with_suffix(".helpers.json"), dict(archive_sha256=archive_sha, helpers=expected))
    return archive_sha


def preflight(runner, model, *, benchmark_image=None, production=None):
    options: Record
    strict = production is None
    if strict:
        from .benchmarks.pins import PIN, qualify

        options = dict(routes="routes", split=2, devices=None, pins=PIN)
    else:
        ensure(benchmark_image is None, "benchmark image requires strict qualification")
        options = production
    endpoint = options.get("endpoint")
    routes = Path(options["routes"] or "routes")
    ctx = options.get("ctx", CTX)
    threads = options.get("threads", 8)
    schema = (json.dumps(TOOLS, ensure_ascii=True, separators=(",", ":")) + "\n").encode()
    actual: Record = dict(schema_sha256=sha(schema))
    if endpoint:
        actual.update(transport="loopback http", endpoint=endpoint)
    else:
        actual["driver_sha256"] = digest(routes)
    pins = options["pins"]
    archive = runner.state / "phase2.tar"
    if not strict and options.get("rebuild_image"):
        actual["rootfs_sha256"] = rebuild_image(archive, pins.get("rootfs_sha256"))
    else:
        actual["rootfs_sha256"] = ensure_archive(
            archive, allow_rebuild=not strict and "rootfs_sha256" not in pins
        )
    identity = None
    if not endpoint:
        identity = file_identity(model)
        actual["model_sha256"] = cached_model_digest(
            runner.state, model, identity, force_hash=strict or "model_sha256" in pins
        )
    check_pins(actual, {k: v for k, v in pins.items() if k in actual})
    archive_sha = actual["rootfs_sha256"]
    if benchmark_image is not None:
        archive, expected = benchmark_image
        ensure(digest(archive) == expected, "M4 archive mismatch")
        archive_sha = expected
    image = runner.prepare(archive, archive_sha=archive_sha)
    if strict:
        actual.update(qualify(gpu_memory()))
    else:
        actual.update(production=options, threads=None if endpoint else threads, ctx=ctx)
    return dict(
        **actual,
        model_identity=identity,
        source_revision=source_hash(),
        image_id=image,
        system_sha256=sha(SYSTEM.encode()),
        schema_version=VERSION,
        context=ctx,
        slots=1,
        seed=42,
        temperature=0,
        cache="server managed" if endpoint else "fresh process per attempt",
        max_requests=options.get("max_requests", MAX_REQUESTS),
        seconds=options.get("timeout", SECONDS),
        generate=options.get("max_tokens", GENERATE),
        margin=MARGIN,
        result_reserve=RESULT,
        model=model.name if model else None,
        flags=[]
        if endpoint
        else flags_for(model, ctx, True, routes=routes, split=options["split"], threads=threads)[
            1:
        ],
    )


def markup_tokens(model):
    """Markup tokens of the loaded GGUF, or None to keep the blanket escape."""
    try:
        return special_tokens(model)
    except (OSError, ValueError, UnicodeError, struct.error):
        return None


@contextmanager
def fresh_model(root, tag, model, deadline, profile):
    options = profile.get("production")
    if options and options.get("endpoint"):
        ensure(source_hash() == profile["source_revision"], "harness changed during run")
        driver = HttpDriver(options["endpoint"], deadline=deadline)
        try:
            with wall_timer(deadline - time.monotonic()):
                ensure(driver("health", {}).get("status") == "ok", "server not ready")
                props = driver("props", {})
                capacity = props["default_generation_settings"]["n_ctx"]
                ensure(
                    type(props["total_slots"]) is int
                    and props["total_slots"] == 1
                    and type(capacity) is int
                    and capacity >= profile["context"],
                    "wrong slot configuration",
                )
                loaded = Path(props["model_path"]).name
                ensure(loaded and (model is None or model.name == loaded), "wrong loaded model")
                # Use the vocabulary of the named file, or of the server's own path when
                # that file is readable here, so results keep code as written.
                driver.special_tokens = markup_tokens(model or Path(props["model_path"]))
                empty = driver("count", request([user("")], profile["generate"]))["input_tokens"]
                ensure(
                    type(empty) is int and 0 < empty < profile["context"], "invalid prompt overhead"
                )
                profile.update(
                    model=loaded,
                    server_context=capacity,
                    template_sha256=sha(props["chat_template"].encode()),
                    build=props.get("build_info"),
                    empty_tokens=empty,
                )
                check_pins(profile, options["pins"])
            yield driver
        finally:
            driver.cancel()
        return
    routes = Path(options["routes"]) if options else Path("routes")
    ensure(
        source_hash() == profile["source_revision"] and digest(routes) == profile["driver_sha256"],
        "harness changed during suite",
    )
    ensure(file_identity(model) == profile["model_identity"], "model changed during suite")
    if not options:
        before = gpu_memory()
    ctx = profile["context"] if options else CTX
    with launch(
        root,
        tag,
        model,
        ctx,
        True,
        threads=profile.get("threads", 8) if options else 8,
        routes=routes,
        deadline=deadline,
        split=options["split"] if options else 2,
        devices=options["devices"] if options else None,
    ) as driver:
        with wall_timer(deadline - time.monotonic()):
            props = driver("props", {})
            ensure(driver.flags == profile["flags"], "launch flags changed")
            ensure(
                props["total_slots"] == 1 and props["default_generation_settings"]["n_ctx"] == ctx,
                "wrong slot configuration",
            )
            ensure(Path(props["model_path"]).resolve() == model.resolve(), "wrong loaded model")
            driver.special_tokens = markup_tokens(model)
            empty = driver("count", request([user("")], profile.get("generate", GENERATE)))[
                "input_tokens"
            ]
            ensure(type(empty) is int and 0 < empty < ctx, "invalid prompt overhead")
            observed = dict(
                template_sha256=sha(props["chat_template"].encode()),
                build=props.get("build_info"),
                empty_tokens=empty,
            )
            if options:
                profile.update(observed)
                check_pins(profile, options["pins"])
            else:
                from .benchmarks.pins import verify_load

                check_pins(observed, {key: profile[key] for key in ("template_sha256", "build")})
                verify_load(before, gpu_memory(), empty)
        yield driver
    log = (root / (tag + ".log")).read_text(errors="replace")
    ensure(not MODEL_FAILURE.search(log), "possible truncation, OOM or context shift")


def one(root, tag, runner, model, base, task, config, **options):
    config = dict(config, initial=manifest(base), require_teardown=True)
    out = root / tag
    start = time.monotonic()
    deadline = start + (config.get("seconds", SECONDS) if "production" in config else SECONDS)
    report = report_for(out)
    try:
        with fresh_model(root, tag, model, deadline, config) as driver:
            loaded = time.monotonic() - start
            report = attempt(out, runner, driver, base, task, config, deadline=deadline, **options)
            report["timing_s"]["model_load"] = loaded
    except (KeyboardInterrupt, Deadline, Exception) as exc:
        status = "infrastructure_error"
        if isinstance(exc, KeyboardInterrupt):
            status = "interrupted"
        if isinstance(exc, Deadline):
            status = "budget_exhausted"
        if (out / "events.jsonl").exists():
            try:
                saved = recover(out)
                if saved["status"] == "unknown_execution_state":
                    status = saved["status"]
                report.update(saved)
            except Exception:
                status = "infrastructure_error"
        report.update(status=status, stop_reason=f"{type(exc).__name__}: {str(exc)[:400]}")
    out.mkdir(exist_ok=True, mode=0o700)
    if runner.journal.exists() and report["status"] != "unknown_execution_state":
        report.update(status="infrastructure_error", stop_reason="sandbox cleanup not confirmed")
    if report["status"] == "verified" and time.monotonic() >= deadline:
        report.update(status="budget_exhausted", stop_reason="deadline during teardown")
    report["elapsed_s"] = time.monotonic() - start
    report["config_hash"] = sha(encoded(config))
    report["teardown_complete"] = not runner.journal.exists()
    store(out / "result.json", finish_report(report))
    return report


def production_profile(runner, profile):
    """Select the qualified treatment only at production and smoke entry points."""
    # Only a completed, discarded shell snapshot can enter the scope-stop path.
    # Unconfirmed tool calls and failed cleanup still block verification.
    runner.benchmark_scope = True
    return dict(profile, stage="5B", feature="verify_on_stop")
