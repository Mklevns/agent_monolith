"""Strict text-only Git snapshots and independent patch verification."""

import hashlib
import os
import re
import stat
import subprocess
from collections.abc import Collection
from pathlib import Path
from tempfile import TemporaryDirectory

from .common import Tree
from .inside import SKIP

MAX_BYTES = 4 * 1024**2
MAX_FILES = 512

BLOCK = {
    ".git",
    ".gitattributes",
    ".gitmodules",
    ".gitconfig",
    ".ssh",
    ".aws",
    ".netrc",
    ".gnupg",
    ".cargo",
    ".env",
    "credentials",
    "id_rsa",
    "id_ed25519",
}


def path_ok(name):
    if not isinstance(name, str) or len(name) > 240 or len(name.split("/")) > 16:
        raise ValueError("invalid path")
    for part in name.split("/"):
        if (
            not re.fullmatch(r"[A-Za-z0-9_.-]+", part)
            or part in (".", "..")
            or part.lower() in BLOCK
            or part in SKIP
            or part.lower().startswith(".env.")
            or part.lower().endswith((".key", ".pem", ".log", ".gguf"))
        ):
            raise ValueError("unsafe or excluded path: " + repr(name))


def validate(tree: Tree, allowed: Collection[str]) -> Tree:
    if type(tree) is not dict or len(tree) > MAX_FILES or not set(tree) <= set(allowed):
        raise ValueError("unexpected destination or file count")
    size = 0
    for name, item in tree.items():
        path_ok(name)
        if (
            type(item) is not list
            or len(item) != 2
            or type(item[0]) is not bool
            or type(item[1]) is not str
        ):
            raise ValueError("invalid entry")
        text = item[1]
        size += len(text.encode())
        if (
            size > MAX_BYTES
            or "\0" in text
            or text.startswith("version https://git-lfs.github.com/spec/")
        ):
            raise ValueError("oversize, binary or LFS content")
        if any("/".join(name.split("/")[:i]) in tree for i in range(1, len(name.split("/")))):
            raise ValueError("path conflict")
    return tree


def read_tree(root, allowed):
    # Only called on private, quiescent copies after the writer exits.
    result: Tree = {}
    total = 0

    def visit(folder, prefix=""):
        nonlocal total
        with os.scandir(folder) as it:
            for entry in it:
                if not prefix and entry.name == ".git" and entry.is_dir(follow_symlinks=False):
                    continue
                key = prefix + entry.name
                path_ok(key)
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    visit(entry.path, key + "/")
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    total += info.st_size
                    if total > MAX_BYTES or len(result) >= MAX_FILES or key not in allowed:
                        raise ValueError("size or destination")
                    result[key] = [
                        bool(info.st_mode & 0o100),
                        Path(entry.path).read_bytes().decode(),
                    ]
                else:
                    raise ValueError("special file or link")

    visit(root)
    return validate(result, allowed)


def git(root, *args, data=b"", extra=None):
    env = dict(
        PATH="/usr/bin:/bin",
        HOME="/nonexistent",
        LC_ALL="C",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL="/dev/null",
        GIT_ATTR_NOSYSTEM="1",
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_OPTIONAL_LOCKS="0",
        GIT_NO_LAZY_FETCH="1",
    )
    return subprocess.run(
        [
            "/usr/bin/git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "protocol.allow=never",
            *args,
        ],
        cwd=root,
        input=data,
        env=env | (extra or {}),
        capture_output=True,
        check=True,
        timeout=30,
    ).stdout


def init(root):
    git(root, "init", "--quiet", "--template=", "-b", "main")


def materialize(root, tree):
    validate(tree, tree)
    for name, (executable, content) in tree.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as f:
            f.write(content.encode())
        path.chmod(0o755 if executable else 0o644)


def commit(root):
    git(root, "add", "--all")
    git(
        root,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-qm",
        "fixture",
        extra={
            "GIT_AUTHOR_DATE": "2025-01-01T00:00:00Z",
            "GIT_COMMITTER_DATE": "2025-01-01T00:00:00Z",
        },
    )
    return git(root, "rev-parse", "HEAD").decode().strip()


def checked_blob(
    root: Path, name: str, size: int, executable: bool, oid: bytes, keep: bool
) -> bytearray:
    """Walk relative to open directories, hashing exactly the bytes we retain."""
    parts = name.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise ValueError("invalid Git path")
    flags = os.O_RDONLY | os.O_NOFOLLOW
    try:
        fd = os.open(root, flags | os.O_DIRECTORY)
        try:
            for part in parts[:-1]:
                parent = fd
                fd = os.open(part, flags | os.O_DIRECTORY, dir_fd=parent)
                os.close(parent)
            leaf = os.open(parts[-1], flags | os.O_NONBLOCK, dir_fd=fd)
        finally:
            os.close(fd)
        with os.fdopen(leaf, "rb", buffering=0) as f:
            info = os.fstat(f.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_size != size
                or bool(info.st_mode & 0o100) != executable
            ):
                raise ValueError("dirty checkout: " + name)
            h = hashlib.sha1(f"blob {size}\0".encode(), usedforsecurity=False)
            data = bytearray()
            left = size
            while left:
                block = f.read(min(1 << 20, left))
                if not block:
                    raise ValueError("short read: " + name)
                left -= len(block)
                h.update(block)
                if keep:
                    data.extend(block)
            final = os.fstat(f.fileno())
            if (
                h.hexdigest().encode() != oid
                or final.st_ctime_ns != info.st_ctime_ns
                or final.st_size != size
            ):
                raise ValueError("dirty checkout: " + name)
            return data
    except OSError as exc:
        raise ValueError("unreadable or linked path: " + name) from exc


def head_commit(meta: Path) -> str | None:
    """Resolve an ordinary files-backend HEAD without reading repository-local Git config."""
    head = meta / "HEAD"
    if head.is_symlink():
        raise ValueError("linked HEAD")
    if not head.is_file():
        return None
    raw = head.read_bytes().strip()
    if raw == b"ref: refs/heads/.invalid":
        # Git writes this sentinel for reftable. Never consult repository-local
        # configuration to resolve an ordinary missing or malformed files ref.
        table = meta / "reftable"
        listing = table / "tables.list"
        if table.is_symlink() or listing.is_symlink() or not listing.is_file():
            return None
        return git(meta.parent, "rev-parse", "--verify", "HEAD").strip().decode()

    # Follow symbolic branches as well as HEAD, bounded like Git's ref resolver.
    for _ in range(5):
        if re.fullmatch(rb"[a-f0-9]{40}", raw):
            return raw.decode("ascii")
        if not raw.startswith(b"ref: "):
            return None
        ref = raw[5:].strip()
        parts = ref.split(b"/")
        if not ref.startswith(b"refs/") or any(p in (b"", b".", b"..") for p in parts):
            return None
        current = meta
        for part in parts:
            current = current / os.fsdecode(part)
            if current.is_symlink():
                raise ValueError("linked ref: " + os.fsdecode(ref))
        if current.is_file():
            raw = current.read_bytes().strip()
            continue
        packed = meta / "packed-refs"
        if packed.is_symlink():
            raise ValueError("linked packed-refs")
        if packed.is_file():
            with packed.open("rb") as refs:
                for line in refs:
                    oid, _, name = line.rstrip(b"\r\n").partition(b" ")
                    if name == ref and re.fullmatch(rb"[a-f0-9]{40}", oid):
                        return oid.decode("ascii")
        return None
    return None


def snapshot(root: Path, rev: str, approved: Collection[str]) -> Tree:
    """Read an ordinary local Git checkout. Never checkout, run filters or consult its hooks."""
    root = Path(root).resolve()
    meta = root / ".git"
    if not re.fullmatch("[a-f0-9]{40}", rev) or not meta.is_dir() or meta.is_symlink():
        raise ValueError("require ordinary SHA-1 checkout and full commit")
    for name in approved:
        path_ok(name)
    if not approved or len(approved) > MAX_FILES:
        raise ValueError("explicit input list required")
    # Use a separate Git dir to ignore repository-local commands, attributes and settings.
    with TemporaryDirectory() as td:
        private = Path(td)
        init(private)
        if any((meta / n).is_symlink() for n in ("index", "objects")):
            raise ValueError("unsupported index or object store")
        env = {"GIT_OBJECT_DIRECTORY": str(meta / "objects"), "GIT_WORK_TREE": str(root)}
        index = private / ".git/index"
        index.write_bytes((meta / "index").read_bytes())
        resolved_head = head_commit(meta)
        if resolved_head is None:
            raise ValueError("unresolved HEAD")
        if resolved_head != rev:
            raise ValueError("requested commit must match HEAD")

        def query(*args):
            return git(private, *args, extra=env)

        # Ignore stat-cache shortcuts by comparing the actual bytes of tracked files.
        if query(
            "diff-index", "--cached", "--no-ext-diff", "--no-textconv", "--name-only", rev, "--"
        ):
            raise ValueError("staged changes; use a clean checkout")
        entries = query("ls-tree", "-rz", "-l", rev).split(b"\0")
        tree: Tree = {}
        total = 0
        for line in filter(None, entries):
            header, raw = line.split(b"\t", 1)
            mode, kind, oid, length = header.split()
            if mode not in (b"100644", b"100755") or kind != b"blob":
                raise ValueError("symlinks and submodules unsupported")
            name = raw.decode()
            keep = name in approved
            if keep:
                total += int(length)
                if total > MAX_BYTES:
                    raise ValueError("snapshot too large")
            data = checked_blob(root, name, int(length), mode == b"100755", oid, keep)
            if keep:
                tree[name] = [mode == b"100755", data.decode()]
        untracked = query("ls-files", "--others", "-z", "--").split(b"\0")
        if any(untracked):
            raise ValueError("untracked files; use clean checkout: " + repr(untracked[:10]))
        if set(tree) != set(approved):
            raise ValueError("missing approved paths")
        return validate(tree, approved)


def manifest(tree):
    return {
        k: {"executable": x, "sha256": hashlib.sha256(s.encode()).hexdigest()}
        for k, (x, s) in sorted(tree.items())
    }


def export(before, after, allowed):
    validate(before, allowed)
    validate(after, allowed)
    with TemporaryDirectory() as td:
        root = Path(td)
        init(root)
        materialize(root, before)
        git(root, "add", "--all")
        base = git(root, "write-tree").decode().strip()
        for name in before:
            (root / name).unlink()
        parents = {
            parent for name in before for parent in Path(name).parents if parent != Path(".")
        }
        for parent in sorted(parents, key=lambda path: len(path.parts), reverse=True):
            (root / parent).rmdir()
        materialize(root, after)
        git(root, "add", "--all")
        patch = git(
            root,
            "diff",
            "--cached",
            "--no-renames",
            "--no-ext-diff",
            "--no-textconv",
            "--no-color",
            "--full-index",
            base,
            "--",
        )
    with TemporaryDirectory() as td:
        clean = Path(td)
        init(clean)
        materialize(clean, before)
        if patch:
            git(clean, "apply", "--whitespace=nowarn", "-", data=patch)
        if read_tree(clean, allowed) != after:
            raise ValueError("independent patch verification failed")
    return patch


def resolve_commit(repo, rev):
    meta = repo.resolve() / ".git"
    if meta.is_symlink() or not meta.is_dir():
        raise ValueError("ordinary checkout required")
    head = head_commit(meta)
    if not head or not re.fullmatch("[a-f0-9]{40}", head) or rev not in ("HEAD", head):
        raise ValueError("requested commit must match HEAD")
    return head


def expand_tracked(repo, rev, *, dirs=(), globs=()):
    from fnmatch import fnmatchcase

    if not dirs and not globs:
        return []
    rev = resolve_commit(repo, rev)
    objects = repo.resolve() / ".git/objects"
    if objects.is_symlink():
        raise ValueError("linked object store")
    with TemporaryDirectory() as td:
        init(td)
        raw = git(
            td, "ls-tree", "-rz", "--name-only", rev, extra={"GIT_OBJECT_DIRECTORY": str(objects)}
        )
    safe = []
    for name in raw.decode().split("\0"):
        try:
            path_ok(name)
        except ValueError:
            continue
        safe.append(name)
    selected = set()
    for directory, patterns in ((True, dirs), (False, globs)):
        for pattern in patterns:
            if directory:
                prefix = pattern.rstrip("/")
                if prefix != ".":
                    path_ok(prefix)
                matches = [p for p in safe if prefix == "." or p.startswith(prefix + "/")]
            else:
                matches = [p for p in safe if fnmatchcase(p, pattern)]
            if not matches:
                raise ValueError(f"no approved tracked matches for {pattern!r}")
            selected.update(matches)
            if len(selected) > MAX_FILES:
                raise ValueError("too many files")
    return sorted(selected)


def apply_patch(repo, rev, initial, data, check):
    root = repo.resolve()
    if manifest(snapshot(root, rev, set(initial))) != initial:
        raise ValueError("initial snapshot mismatch")
    with TemporaryDirectory() as td:
        init(td)
        env = {"GIT_DIR": str(Path(td) / ".git"), "GIT_WORK_TREE": str(root)}
        git(root, "apply", "--check", "--whitespace=nowarn", data=data, extra=env)
        if not check:
            resolve_commit(root, rev)
            git(root, "apply", "--whitespace=nowarn", data=data, extra=env)
