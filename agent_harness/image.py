"""Build a local, deterministic, minimal Linux rootfs from installed system files."""

import io
import os
import re
import subprocess
import tarfile
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from .common import digest
from .journal import sync_dir


def archive_path(path):
    """Map system paths through the lib and lib64 symlinks in the rootfs."""
    name = str(path).lstrip("/")
    return "usr/" + name if name.startswith(("lib/", "lib64/")) else name


@contextmanager
def atomic_archive(target):
    """Publish only a closed and synced archive, even when extending an existing tar."""
    dest = Path(target)
    with NamedTemporaryFile(
        dir=dest.parent, prefix=f".{dest.name}.", suffix=".tmp", delete=False
    ) as f:
        tmp = Path(f.name)
    try:
        yield tmp
        with tmp.open("rb") as built:
            os.fsync(built.fileno())
        os.replace(tmp, dest)
        sync_dir(dest.parent)
    finally:
        tmp.unlink(missing_ok=True)


def build(target):
    sources = {}

    def add(p, dest=None):
        src = Path(p).resolve(strict=True)
        if not src.is_file() or not src.is_relative_to("/usr"):
            raise ValueError(str(p))
        sources[archive_path(dest or p)] = src

    for tool in "python3 rustc bash gcc cc ld as cat head tail sleep ls rm mkdir cp env stat grep find sed sort cut true".split():
        add("/usr/bin/" + tool)
    add("/usr/bin/bash", "/usr/bin/sh")
    python_dirs = subprocess.check_output(
        [
            "/usr/bin/python3",
            "-I",
            "-c",
            "import sysconfig as s; print(s.get_path('stdlib')); print(s.get_config_var('DESTSHARED') or '')",
        ],
        text=True,
    ).splitlines()
    for directory in filter(None, python_dirs):
        lib = Path(directory)
        if not lib.is_absolute() or not lib.is_dir():
            raise ValueError("missing system Python library: " + directory)
        for p in lib.rglob("*"):
            if p.suffix in (".py", ".so") and not set(p.parts) & {
                "site-packages",
                "dist-packages",
                "test",
                "tests",
                "idlelib",
                "tkinter",
            }:
                add(p)
    gcc = Path(
        subprocess.check_output(["/usr/bin/gcc", "-print-libgcc-file-name"], text=True).strip()
    ).parent
    for p in [
        gcc / "collect2",
        gcc / "liblto_plugin.so",
        *gcc.glob("crt*.o"),
        *gcc.glob("libgcc*"),
        Path(str(gcc).replace("/usr/lib/", "/usr/libexec/")) / "liblto_plugin.so",
        Path(str(gcc).replace("/usr/lib/", "/usr/libexec/")) / "collect2",
    ]:
        if p.exists():
            add(p)
    rust = Path(
        subprocess.check_output(
            ["/usr/bin/rustc", "--print", "target-libdir"], env={"PATH": "/usr/bin"}, text=True
        ).strip()
    )
    if not rust.is_absolute():
        raise ValueError("missing system Rust target directory")
    for p in rust.iterdir():
        if p.suffix in (".rlib", ".rmeta", ".so", ".o"):
            add(p)
    libc = Path(
        subprocess.check_output(
            ["/usr/bin/gcc", "-print-file-name=libc.so"], env={"PATH": "/usr/bin"}, text=True
        ).strip()
    )
    if not libc.is_absolute():
        raise ValueError("missing system C development libraries")
    libdir = libc.parent.resolve(strict=True)
    for name in "crt1.o Scrt1.o crti.o crtn.o libc.so libc_nonshared.a libm.so libmvec.so.1 libdl.a librt.a libpthread.a libutil.a".split():
        if name == "libmvec.so.1" and not (libdir / name).exists():
            continue
        add(libdir / name)
    for name, src in list(sources.items()):
        if not (
            name.startswith("usr/bin/")
            or "lib-dynload/" in name
            or name.endswith(("/collect2", "/liblto_plugin.so"))
        ):
            continue
        deps = subprocess.run(
            ["/usr/bin/ldd", str(src)],
            env={"PATH": "/usr/bin", "LC_ALL": "C"},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        if "not found" in deps:
            raise ValueError(deps)
        for dep in re.findall(r"(/[^\s]+) \(0x", deps):
            add(dep)
    with atomic_archive(target) as tmp:
        with tarfile.open(tmp, "w") as tar:

            def entry(name, kind, mode, body=b"", link=""):
                t = tarfile.TarInfo(name)
                t.type, t.mode, t.linkname, t.size = kind, mode, link, len(body)
                tar.addfile(t, io.BytesIO(body))

            for name in [
                "tmp",
                "work",
                "run",
                "etc",
                "opt",
                "usr/bin",
                "usr/lib64",
                "usr/lib",
                "home",
                "proc",
                "sys",
                "dev",
            ]:
                entry(name, tarfile.DIRTYPE, 0o755)
            for name in ["bin", "lib64", "lib"]:
                entry(name, tarfile.SYMTYPE, 0o777, link="usr/" + name)
            entry(
                "etc/passwd",
                tarfile.REGTYPE,
                0o644,
                b"root:x:0:0::/:/bin/sh\nagent:x:10001:10001::/tmp:/bin/bash\n",
            )
            entry("etc/group", tarfile.REGTYPE, 0o644, b"root:x:0:\nagent:x:10001:\n")
            entry(
                "opt/inside.py",
                tarfile.REGTYPE,
                0o444,
                Path(__file__).with_name("inside.py").read_bytes(),
            )
            entry(
                "opt/tool_helper.py",
                tarfile.REGTYPE,
                0o444,
                Path(__file__).with_name("tool_helper.py").read_bytes(),
            )
            for name, src in sorted(sources.items()):
                t = tarfile.TarInfo(name)
                t.mode = 0o755 if os.access(src, os.X_OK) else 0o644
                t.size = src.stat().st_size
                with src.open("rb") as f:
                    tar.addfile(t, f)
    return digest(Path(target))
