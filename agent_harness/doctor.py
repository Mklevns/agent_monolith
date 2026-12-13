"""Read-only environment probes. Never infer usable CUDA memory from PCI discovery."""
import hashlib
import os
import platform
import subprocess
from pathlib import Path
from .gguf import metadata

ROOT = Path(os.environ.get("LLAMA_ROOT", Path.home()/"llama.cpp"))
BIN = ROOT/"build/bin"


def run(*argv):
    try:
        p = subprocess.run(argv, text=True, capture_output=True, timeout=10)
        return ((p.stdout or p.stderr) if not p.returncode else (p.stderr or p.stdout)).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return str(e)


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def gpu_memory():
    raw = run("nvidia-smi", "--query-gpu=index,memory.total,memory.used,memory.free",
              "--format=csv,noheader,nounits")
    rows = {}
    for line in raw.splitlines():
        try:
            idx, total, used, free = map(int, line.split(","))
        except ValueError:
            return {}
        rows[str(idx)] = dict(total=total, used=used, free=free)
    return rows


def doctor(model):
    cards = []
    for info in sorted(Path("/proc/driver/nvidia/gpus").glob("*/information")):
        cards.append(dict(pci=info.parent.name, model=info.read_text().splitlines()[0].split(":", 1)[1].strip()))
    cpu = next(line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
               if line.startswith("model name"))
    libraries = ["llama-server", "libllama-server-impl.so", "libllama-common.so",
                 "libllama.so", "libggml-cuda.so", "libggml-cpu.so"]
    enforce = Path("/sys/fs/selinux/enforce")
    return dict(schema_version=1, python=platform.python_version(),
                os=platform.freedesktop_os_release()["PRETTY_NAME"], kernel=platform.release(),
                cpu=cpu, memory=Path("/proc/meminfo").read_text().splitlines()[0],
                filesystem=run("findmnt","-n","-o","SOURCE,FSTYPE","-T",str(model)),
                podman=run("rpm","-q","podman"), image="pending M1",
                selinux_enforce=enforce.read_text().strip() if enforce.exists() else None,
                getenforce=run("getenforce"), cgroup_v2=Path("/sys/fs/cgroup/cgroup.controllers").exists(),
                cards=cards, gpu_MiB=gpu_memory(), devices=[p.name for p in Path("/dev").glob("nvidia*")],
                server=run(BIN/"llama-server","--version"), commit=run("git","-C",ROOT,"rev-parse","HEAD"),
                binaries={x:digest(BIN/x) for x in libraries if (BIN/x).exists()},
                model=dict(name=model.name, size=model.stat().st_size, sha256=digest(model), gguf=metadata(model)),
                sources={str(p):digest(p) for p in [*sorted(Path("agent_harness").glob("*.py")),
                         Path("routes.cpp"),Path("build.sh"),Path("routes")] if p.exists()})
