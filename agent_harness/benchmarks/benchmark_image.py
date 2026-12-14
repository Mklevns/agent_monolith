"""Extend the pinned rootfs offline. No installation into the host interpreter."""

import io
import re
import shutil
import subprocess
import tarfile
import zipfile
from pathlib import Path

from ..common import digest, ensure, sha
from ..image import archive_path, atomic_archive
from .pins import PIN

ROOT = Path(".m1-cache")
IMAGE = ROOT / "phase4.tar"


def purelib():
    # Fedora defaults to /usr/local for installs, outside isolated Python's site dirs.
    script = """
import site, sys, sysconfig
path = sysconfig.get_path("purelib", vars={"base": sys.base_prefix, "platbase": sys.base_exec_prefix})
print(path if path in site.getsitepackages() else "")
"""
    path = subprocess.check_output(["/usr/bin/python3", "-I", "-c", script], text=True).strip()
    ensure(Path(path).is_absolute(), "missing system Python purelib directory")
    return path


def build():
    base = ROOT / "phase2.tar"
    ensure(digest(base) == PIN["rootfs_sha256"], "unexpected M3 archive")
    with atomic_archive(IMAGE) as tmp:
        shutil.copyfile(base, tmp)
        extend(tmp)
    return digest(IMAGE)


def extend(tmp):
    cargo = Path("/usr/bin/cargo")
    deps = subprocess.check_output(
        ["/usr/bin/ldd", cargo], env={"LC_ALL": "C", "PATH": "/usr/bin"}, text=True
    )
    ensure("not found" not in deps, "missing cargo libraries")
    with tarfile.open(tmp, "a") as tar:
        names = set(tar.getnames())

        def add(name, data, mode=0o644):
            ensure(
                name not in names and ".." not in Path(name).parts and not name.startswith("/"),
                name,
            )
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = mode
            tar.addfile(info, io.BytesIO(data))
            names.add(name)

        add("usr/bin/cargo", cargo.read_bytes(), 0o755)
        for dep in sorted(set(re.findall(r"(/[^\s]+) \(0x", deps))):
            name = archive_path(dep)
            if name not in names:
                add(name, Path(dep).read_bytes(), 0o755)
        site_packages = archive_path(purelib())
        for line in Path("benchmarks/v1/wheels.sha256").read_text().splitlines():
            expected, wheel = line.split()
            data = (ROOT / "m4-wheels" / wheel).read_bytes()
            ensure(sha(data) == expected, wheel)
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for path in sorted(z.namelist()):
                    if not path.endswith("/"):
                        add(site_packages + "/" + path, z.read(path))
