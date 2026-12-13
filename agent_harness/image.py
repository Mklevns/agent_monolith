"""Build a local, deterministic, minimal Fedora rootfs from installed system files."""
import io
import os
from pathlib import Path
import re
import subprocess
import tarfile
from .doctor import digest


def build(target):
    sources={}
    def add(p,dest=None):
        src=Path(p).resolve(strict=True)
        if not src.is_file() or not src.is_relative_to("/usr"):
            raise ValueError(str(p))
        name = str(dest or p).lstrip("/")
        if name.startswith("lib64/"):
            name = "usr/" + name
        sources[name] = src
    for tool in "python3 rustc bash gcc cc ld as cat head tail sleep ls rm mkdir cp env stat grep find sed sort cut true".split():
        add("/usr/bin/"+tool)
    add("/usr/bin/bash","/usr/bin/sh")
    version=subprocess.check_output(["/usr/bin/python3","-I","-c","import sys;print('%d.%d'%sys.version_info[:2])"],text=True).strip()
    lib=Path("/usr/lib64/python"+version)
    for p in lib.rglob("*"):
        if p.suffix in (".py",".so") and not set(p.parts)&{"site-packages","test","tests","idlelib","tkinter"}:
            add(p)
    gcc=Path(subprocess.check_output(["/usr/bin/gcc","-print-libgcc-file-name"],text=True).strip()).parent
    for p in [*gcc.glob("crt*.o"),*gcc.glob("libgcc*"),Path(str(gcc).replace("/usr/lib/","/usr/libexec/"))/"liblto_plugin.so",
              Path(str(gcc).replace("/usr/lib/","/usr/libexec/"))/"collect2"]:
        if p.exists():
            add(p)
    for p in Path("/usr/lib/rustlib/x86_64-unknown-linux-gnu/lib").iterdir():
        if p.suffix in (".rlib",".rmeta",".so",".o"):
            add(p)
    for name in "crt1.o Scrt1.o crti.o crtn.o libc.so libc_nonshared.a libm.so libmvec.so.1 libdl.a librt.a libpthread.a libutil.a".split():
        add("/usr/lib64/"+name)
    for name,src in list(sources.items()):
        if not (name.startswith("usr/bin/") or "lib-dynload/" in name or name.endswith(("/collect2","/liblto_plugin.so"))):
            continue
        deps=subprocess.run(["/usr/bin/ldd",str(src)],env={"PATH":"/usr/bin","LC_ALL":"C"},
                            capture_output=True,text=True,check=True).stdout
        if "not found" in deps:
            raise ValueError(deps)
        for dep in re.findall(r"(/[^\s]+) \(0x",deps):
            add(dep)
    with tarfile.open(target,"w") as tar:
        def entry(name,kind,mode,body=b"",link=""):
            t=tarfile.TarInfo(name)
            t.type,t.mode,t.linkname,t.size=kind,mode,link,len(body)
            tar.addfile(t,io.BytesIO(body))
        for name in ["tmp","work","run","etc","opt","usr/bin","usr/lib64","usr/lib","home","proc","sys","dev"]:
            entry(name,tarfile.DIRTYPE,0o755)
        for name in ["bin","lib64","lib"]:
            entry(name,tarfile.SYMTYPE,0o777,link="usr/"+name)
        entry("etc/passwd",tarfile.REGTYPE,0o644,b"root:x:0:0::/:/bin/sh\nagent:x:10001:10001::/tmp:/bin/bash\n")
        entry("etc/group",tarfile.REGTYPE,0o644,b"root:x:0:\nagent:x:10001:\n")
        entry("opt/inside.py",tarfile.REGTYPE,0o444,Path(__file__).with_name("inside.py").read_bytes())
        entry("opt/tool_helper.py",tarfile.REGTYPE,0o444,Path(__file__).with_name("tool_helper.py").read_bytes())
        for name,src in sorted(sources.items()):
            t=tarfile.TarInfo(name)
            t.mode=0o755 if os.access(src,os.X_OK) else 0o644
            t.size=src.stat().st_size
            with src.open("rb") as f:
                tar.addfile(t,f)
    return digest(Path(target))
