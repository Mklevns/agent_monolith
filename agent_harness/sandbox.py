"""Rootless Podman boundary. No bind mounts, network fallback or implicit pulls."""

import fcntl
import hashlib
import json
import os
import re
import selectors
import signal
import subprocess
import time
import uuid
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from pathlib import Path

from .cache import load_cache, remember
from .common import Record, Tree, digest, ensure
from .journal import publish, sync_dir
from .output import Capture, Logs
from .schema import decode
from .snapshot import validate

REQUIRED = set(
    "nonroot caps no_privs seccomp label private_net mounts root_ro cpu memory swap pids workspace temp canary".split()
)
HELPER = ["/usr/bin/python3", "-I", "-B", "/opt/inside.py"]
TOOL = ["/usr/bin/python3", "-I", "-B", "/opt/tool_helper.py"]
LABEL = "io.agent-harness.phase1=managed"
OWNER = "io.agent-harness.state"
LOG_LIMIT = 65536


def require(values: Record) -> None:
    ensure(
        set(values) == REQUIRED and all(v is True for v in values.values()),
        "isolation check failed: " + repr(values),
    )


def bounded(
    argv: list[str],
    env: dict[str, str],
    timeout: float,
    limit: int = LOG_LIMIT,
    data: bytes = b"",
    sink: Callable[[bytes], None] | None = None,
) -> Record:
    """Drain both pipes, retain a bounded prefix and kill the client group on expiry."""
    start = time.monotonic()
    proc = subprocess.Popen(
        argv,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
    streams = (proc.stdout, proc.stderr, proc.stdin)
    buffers = [bytearray(), bytearray()]
    total = 0
    expired = False
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ, 0)
            selector.register(proc.stderr, selectors.EVENT_READ, 1)
            if data:
                selector.register(proc.stdin, selectors.EVENT_WRITE, 2)
            else:
                proc.stdin.close()
            view = memoryview(data)
            while selector.get_map():
                left = timeout - (time.monotonic() - start)
                if left <= 0:
                    raise subprocess.TimeoutExpired(argv, timeout)
                for key, _ in selector.select(left):
                    if key.data == 2:
                        try:
                            view = view[os.write(key.fd, view[:4096]) :]
                        except BrokenPipeError:
                            view = view[:0]
                        if view:
                            continue
                    else:
                        chunk = os.read(key.fd, 65536)
                        if chunk:
                            if sink is not None and key.data == 0:
                                sink(chunk)
                                continue
                            buffers[key.data].extend(chunk[: max(0, limit - total)])
                            total += len(chunk)
                            continue
                    selector.unregister(key.fileobj)
                    streams[key.data].close()
            proc.wait(max(0, timeout - time.monotonic() + start))
    except subprocess.TimeoutExpired:
        expired = True
    finally:
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        proc.wait()
        for stream in streams:
            stream.close()
    return dict(
        code=proc.returncode,
        timeout=expired,
        omitted=max(0, total - limit),
        stdout=buffers[0].decode(errors="replace"),
        stderr=buffers[1].decode(errors="replace"),
        seconds=time.monotonic() - start,
    )


def bounded_streams(capture: Capture) -> tuple[bytes, bytes, int]:
    """Preserve head and tail for truncated verification streams within the total cap."""
    marker = b"\n...\n"
    out: list[bytes] = []
    for stream, tail, total in zip(capture.streams, capture.stream_tails, capture.totals):
        keep = len(stream)
        if keep == total or not tail or not keep:
            out.append(bytes(stream))
        elif keep > len(tail) + len(marker):
            head_len = keep - len(tail) - len(marker)
            out.append(bytes(stream[:head_len]) + marker + bytes(tail))
        else:
            # Very small quotas may only have space for the final diagnostic.
            suffix = bytes(tail[-keep:])
            out.append(bytes(stream[: keep - len(suffix)]) + suffix)
    omitted = sum(capture.totals) - len(out[0]) - len(out[1])
    return out[0], out[1], omitted


def checked(response: Record) -> str:
    if response["timeout"] or response["code"] or response["omitted"]:
        raise RuntimeError(
            f"Podman or helper failed ({response['code']}): " + response["stderr"][:800]
        )
    return response["stdout"].strip()


class InvalidSnapshot(ValueError):
    """The collector rejected output from a completed command."""

    def __init__(self, message: str, unapproved: tuple[str, ...] = (), more: int = 0) -> None:
        super().__init__(message)
        self.unapproved = unapproved
        self.more = more


def unapproved_names(report: dict) -> tuple[tuple[str, ...], int]:
    """Bound the container's list of stray file names. Malformed detail is dropped, not trusted."""
    names, more = report.get("unapproved", []), report.get("more", 0)
    if (
        set(report) - {"error", "unapproved", "more"}
        or type(names) is not list
        or len(names) > 8
        or type(more) is not int
        or not 0 <= more <= 512
        or any(type(n) is not str or not n.isprintable() or not 0 < len(n) <= 120 for n in names)
    ):
        return (), 0
    return tuple(names), more


SCRATCH_FILES, SCRATCH_BYTES = 32, 262144
# Opaque archive of build output carried between shell commands. The helper bounds the
# payload at 48 MiB. The extra room is tar framing.
CARRY_LIMIT = 64 * 1024**2


def carry_out(runner, name: str, exclude: Collection[str]) -> tuple[bytes, Record]:
    """Fetch the workspace files the host does not hold as text, as an opaque tar."""
    blob = bytearray()
    over = False

    def sink(chunk: bytes) -> None:
        nonlocal over
        if len(blob) + len(chunk) > CARRY_LIMIT:
            over = True
        else:
            blob.extend(chunk)

    result = runner.pod(
        "exec",
        "-i",
        name,
        *HELPER,
        "carry_out",
        timeout=60,
        data=json.dumps(sorted(exclude)).encode(),
        sink=sink,
    )
    if result["timeout"] or result["code"] or over:
        raise RuntimeError("carry archive unavailable")
    stats = json.loads(result["stderr"])
    if type(stats) is not dict or any(
        type(stats.get(key)) is not int or stats[key] < 0 for key in ("files", "bytes", "skipped")
    ):
        raise RuntimeError("invalid carry report")
    return bytes(blob), {key: stats[key] for key in ("files", "bytes", "skipped")}


def carry_in(runner, name: str, blob: bytes) -> None:
    """Restore a carried archive into a freshly seeded workspace."""
    checked(runner.pod("exec", "-i", name, *HELPER, "carry_in", timeout=60, data=blob))


def scratch_ok(scratch: Tree) -> Tree:
    """Bound a set of scratch files. They live for one session and never join the patch."""
    if len(scratch) > SCRATCH_FILES:
        raise ValueError("too many scratch files")
    if sum(len(item[1].encode()) for item in scratch.values()) > SCRATCH_BYTES:
        raise ValueError("scratch files too large")
    return scratch


def collect_workspace(runner, name, allowed, scratch=False):
    """Return the approved tree. With scratch, return (tree, scratch files, dropped names, more)."""
    spec = {"allowed": sorted(allowed), "scratch": True} if scratch else sorted(allowed)
    result = runner.pod(
        "exec",
        "-i",
        name,
        *HELPER,
        "collect",
        limit=26 * 1024**2,
        data=json.dumps(spec).encode(),
    )
    tree = decode(checked(result))
    if isinstance(tree, dict) and tree.get("error") == "invalid_snapshot":
        raise InvalidSnapshot("collector rejected workspace", *unapproved_names(tree))
    try:
        if not scratch:
            return validate(tree, allowed)
        if type(tree) is not dict or set(tree) != {"tree", "scratch", "dropped", "more"}:
            raise ValueError("invalid scratch report")
        approved = validate(tree["tree"], allowed)
        names, more = unapproved_names(
            dict(error="invalid_snapshot", unapproved=tree["dropped"], more=tree["more"])
        )
        dropped = list(names)
        kept: Tree = {}
        if type(tree["scratch"]) is not dict:
            raise ValueError("invalid scratch report")
        for path in sorted(tree["scratch"]):
            item = tree["scratch"][path]
            try:
                candidate = {**kept, path: item}
                validate({**approved, **candidate}, set(approved) | set(candidate))
                scratch_ok(candidate)
                if path in allowed:
                    raise ValueError("approved path reported as scratch")
            except ValueError:
                # Unsafe name, binary content, conflict or over the scratch bounds.
                if type(path) is str and path.isprintable() and 0 < len(path) <= 120:
                    dropped.append(path)
                else:
                    more += 1
                continue
            kept = candidate
        return approved, kept, tuple(dropped[:8]), more + max(0, len(dropped) - 8)
    except ValueError as exc:
        raise InvalidSnapshot("invalid workspace") from exc


def flags(name, image, lease, memory_mb=1024):
    if memory_mb not in (128, 1024):
        raise ValueError("invalid memory profile")
    if not re.fullmatch("[0-9a-f]{64}", image):
        raise ValueError("require exact image ID")
    return [
        "run",
        "-d",
        "--name",
        name,
        "--label",
        LABEL,
        "--pull=never",
        "--network=none",
        "--no-hosts",
        "--no-hostname",
        "--http-proxy=false",
        "--log-driver=none",
        "--user=10001:10001",
        "--passwd=false",
        "--cap-drop=all",
        "--security-opt=no-new-privileges",
        "--read-only",
        "--read-only-tmpfs=false",
        "--pids-limit=64",
        "--cpus=2",
        f"--memory={memory_mb}m",
        f"--memory-swap={memory_mb}m",
        "--ulimit=core=0:0",
        "--ulimit=nofile=256:256",
        # The Rust fixture runs its compiled binary under /work. Podman 6.2
        # rejects the kernel's nr_inodes option in --tmpfs.
        "--tmpfs=/work:rw,exec,nosuid,nodev,size=64m,mode=1777",
        "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=128m,mode=1777",
        "--env=HOME=/tmp",
        "--env=PATH=/usr/bin:/bin",
        "--env=LANG=C.UTF-8",
        "--workdir=/work",
        "--timeout",
        str(lease),
        image,
        "/usr/bin/sleep",
        str(lease),
    ]


class Runner:
    def __init__(self, state: Path) -> None:
        if state.is_symlink():
            raise ValueError("refuse symlinked state directory")
        self.state = state.resolve()
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.state.stat().st_uid != os.getuid() or self.state.stat().st_mode & 0o077:
            raise ValueError("runner state must be private to the current user")
        config = self.state / "config"
        (config / "containers").mkdir(parents=True, exist_ok=True)
        # Podman 6.2 looks for subscription mounts relative to HOME, not XDG_CONFIG_HOME.
        # Select our file explicitly without changing the user's HOME or global config.
        self.mounts_file = config / "containers/mounts.conf"
        self.mounts_file.write_text("# no host secrets\n")
        self.env = {
            k: os.environ[k]
            for k in ("HOME", "USER", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
            if k in os.environ
        }
        self.env.update(PATH="/usr/bin:/bin", LC_ALL="C", XDG_CONFIG_HOME=str(config))
        self.journal = self.state / "active"
        self.owner = hashlib.sha256(os.fsencode(self.state)).hexdigest()
        self._locked = False
        self.image: str | None = None
        self.benchmark_scope = False
        self.metrics: list[Record] = []

    def pod(self, *args, timeout=30, limit=LOG_LIMIT, data=b"", sink=None):
        return bounded(
            ["/usr/bin/podman", "--default-mounts-file", str(self.mounts_file), *args],
            self.env,
            timeout,
            limit,
            data,
            sink,
        )

    def prepare(self, archive: Path, *, archive_sha: str | None = None) -> str:
        self.image = None
        info = json.loads(checked(self.pod("info", "--format=json")))
        host = info["host"]
        security = host["security"]
        if (
            os.getuid() == 0
            or not security.get("rootless")
            or not security.get("selinuxEnabled")
            or not security.get("seccompEnabled")
            or host["cgroupVersion"] != "v2"
            or Path("/sys/fs/selinux/enforce").read_text().strip() != "1"
        ):
            raise RuntimeError("rootless, SELinux enforcement, seccomp and cgroup v2 required")
        if archive_sha is None:
            archive_sha = digest(archive)
        ensure(re.fullmatch("[0-9a-f]{64}", archive_sha), "invalid archive hash")
        path = self.state / "images.json"
        cache = load_cache(path)
        cached = cache.get(archive_sha)
        if isinstance(cached, str) and re.fullmatch("[0-9a-f]{64}", cached):
            result = self.pod("image", "exists", cached, timeout=5)
            if result["code"] == 0 and not result["timeout"]:
                remember(path, cache, archive_sha, cached, 16)
                self.image = cached
                return cached
        image = checked(self.pod("import", str(archive.resolve()), timeout=180)).removeprefix(
            "sha256:"
        )
        if not re.fullmatch("[0-9a-f]{64}", image):
            raise RuntimeError("missing imported image ID")
        remember(path, cache, archive_sha, image, 16)
        self.image = image
        return image

    def remove(self, name: str) -> float:
        if not re.fullmatch("ah-m1-[0-9a-f]{32}", name):
            raise RuntimeError("invalid recovery record")
        start = time.monotonic()
        status = self.pod(
            "container", "inspect", "--format", "{{json .Config.Labels}}", name, timeout=2
        )
        missing = (
            status["code"] in (1, 125)
            and not status["timeout"]
            and not status["omitted"]
            and status["stderr"].strip() == f'Error: no such container "{name}"'
        )
        if not missing:
            labels = decode(checked(status))
            # Only a durable marker can identify a legacy, unscoped container.
            marker = self.journal.exists() and self.journal.read_text().strip() == name
            if labels.get("io.agent-harness.phase1") != "managed" or not (
                labels.get(OWNER) == self.owner or (OWNER not in labels and marker)
            ):
                raise RuntimeError("refuse removal of an unrelated container")
            checked(self.pod("rm", "-f", "-t", "0", name, timeout=4))
        check = self.pod("container", "exists", name, timeout=2)
        if check["code"] != 1 or check["timeout"]:
            raise RuntimeError("teardown unconfirmed")
        if self.journal.exists() and self.journal.read_text().strip() == name:
            self.journal.unlink()
            sync_dir(self.state)
        return time.monotonic() - start

    def reap(self) -> float:
        """Reconcile the durable marker and managed containers under this state's lock."""
        if not self._locked:
            raise RuntimeError("reaping requires the runner lock")
        start = time.monotonic()
        if self.journal.exists():
            self.remove(self.journal.read_text().strip())
        # The managed label is shared by all checkouts. Never reap a different
        # state directory's live work, even if the container name looks valid.
        listing = checked(
            self.pod(
                "ps",
                "-a",
                "--filter",
                "label=" + LABEL,
                "--format",
                '{{.Names}} {{.Label "' + OWNER + '"}}',
            )
        )
        for row in listing.splitlines():
            name, _, owner = row.partition(" ")
            if owner == self.owner and re.fullmatch("ah-m1-[0-9a-f]{32}", name):
                self.remove(name)
        return time.monotonic() - start

    @contextmanager
    def lock(self) -> Iterator[None]:
        with (self.state / "lock").open("a") as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._locked = True
            try:
                self.reap()
                yield
            finally:
                self._locked = False

    def launch_args(self, name, lease, memory_mb=1024):
        args = flags(name, self.image, lease, memory_mb)
        return [args[0], "--label", OWNER + "=" + self.owner, *args[1:]]

    @contextmanager
    def container(
        self,
        timeout: int,
        canary: str,
        memory_mb: int = 1024,
        *,
        marker: bool = True,
        seed_tree: Tree | None = None,
    ) -> Iterator[str]:
        """marker=False is for the code-mode script container, which lives while tool
        containers start and stop inside it. It carries the owner label, so reap()
        removes it after a crash without the single durable marker."""
        if marker and self.journal.exists():
            self.reap()
        name = "ah-m1-" + uuid.uuid4().hex
        args = self.launch_args(name, timeout + 60, memory_mb)
        if marker:
            publish(self.journal, name.encode())
        metric: Record = {"name": name}
        self.metrics.append(metric)
        try:
            start = time.monotonic()
            checked(self.pod(*args))
            if seed_tree is None:
                response = self.pod("exec", name, *HELPER, "inspect", str(canary))
            else:
                response = self.pod(
                    "exec",
                    "-i",
                    name,
                    *HELPER,
                    "inspect_seed",
                    str(canary),
                    data=json.dumps(seed_tree).encode(),
                )
            checks = json.loads(checked(response))
            issues = checks.pop("mount_issues", None)
            metric.update(checks=checks, startup_s=time.monotonic() - start, mount_issues=issues)
            if issues:
                raise RuntimeError("rejected container mounts: " + json.dumps(issues))
            if issues != []:
                raise RuntimeError("missing mount inspection details")
            require(checks)
            yield name
        finally:
            metric["teardown_s"] = self.remove(name)

    def script_argv(self, name: str) -> list[str]:
        return [
            "/usr/bin/podman",
            "--default-mounts-file",
            str(self.mounts_file),
            "exec",
            "-i",
            name,
            "/usr/bin/python3",
            "-I",
            "-B",
            "-c",
        ]

    def run(
        self,
        tree: Tree,
        allowed: Collection[str],
        argv: list[str],
        timeout: int = 15,
        canary: str = "/host-secret",
    ) -> tuple[Record, Tree | None]:
        if type(timeout) is not int or not 1 <= timeout <= 600:
            raise ValueError("timeout outside policy")
        validate(tree, allowed)
        if not isinstance(argv, list) or not argv or not all(isinstance(x, str) for x in argv):
            raise ValueError("argv required")
        with self.container(timeout, canary, seed_tree=tree) as name:
            capture = Capture(Logs(per_call=LOG_LIMIT), expect_start=True)
            outer = self.pod(
                "exec",
                "-i",
                name,
                *TOOL,
                timeout=timeout,
                sink=capture.feed,
                data=json.dumps(["verify", {"argv": argv}]).encode(),
            )
            if outer["timeout"]:
                if not capture.started or capture.exit is not None:
                    raise RuntimeError("verification transport timeout")
            else:
                checked(outer)
                if capture.exit is None or capture.buffer:
                    raise RuntimeError("missing verification exit frame")
            stdout, stderr, omitted = bounded_streams(capture)
            response = dict(
                code=capture.exit,
                timeout=outer["timeout"],
                seconds=outer["seconds"],
                stdout=stdout.decode(errors="replace"),
                stderr=stderr.decode(errors="replace"),
                omitted=omitted,
            )
            if response["timeout"]:
                return response, tree
            try:
                result = collect_workspace(self, name, allowed)
            except InvalidSnapshot:
                # No candidate tree can be accepted or compared as unchanged.
                result = None
        return response, result
