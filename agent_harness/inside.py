"""Runs inside the immutable image only, via /usr/bin/python3 -I -B."""
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tarfile


def mount_issues(mounts, secrets_present, devices):
    # Report only container destinations, never mount sources, options or secret contents.
    known={"/","/work","/tmp","/proc","/dev","/sys","/run/.containerenv",
           "/etc/hostname","/etc/hosts","/etc/resolv.conf",
           "/dev/pts","/dev/shm","/dev/mqueue","/dev/console","/dev/ptmx",
           "/dev/null","/dev/zero","/dev/full","/dev/random","/dev/urandom","/dev/tty"}
    rejected=[{"unexpected_mount":m[4],"filesystem":m[m.index("-")+1]}
              for m in mounts if m[4] not in known
              and not m[4].startswith(("/proc/","/sys/"))]
    if secrets_present:
        rejected.append({"forbidden_path":"/run/secrets"})
    rejected.extend({"forbidden_device":str(dev)} for dev in devices)
    return rejected


def cgroup_checks(root):
    def numbers(name, count):
        try:
            fields=(root/name).read_text().split()
            if len(fields)==count and all(v.isdecimal() for v in fields):
                return tuple(map(int,fields))
        except (OSError,ValueError):
            pass
        return (-1,)*count

    quota,period=numbers("cpu.max",2)
    return dict(cpu=0<quota<=2*period, memory=0<numbers("memory.max",1)[0]<=1024**3,
                swap=numbers("memory.swap.max",1)[0]==0, pids=0<numbers("pids.max",1)[0]<=64)


def forbidden_devices(root):
    return [dev for dev in root.iterdir() if dev.name.startswith(("nvidia","dri","kvm"))]


def inspect():
    status=dict(line.split(":",1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
    mounts=[s.split() for s in Path("/proc/self/mountinfo").read_text().splitlines()]
    issues=mount_issues(mounts,os.path.lexists("/run/secrets"),forbidden_devices(Path("/dev")))
    def bounded(path,limit):
        v=os.statvfs(path)
        return (v.f_blocks*v.f_frsize <= limit and
                any(m[4]==path and m[m.index("-")+1]=="tmpfs" for m in mounts))
    return dict(nonroot=os.getuid()==10001 and os.getgid()==10001,
                caps=all(int(status[x],16)==0 for x in ("CapEff","CapBnd","CapPrm")),
                no_privs=int(status["NoNewPrivs"])==1,seccomp=int(status["Seccomp"])==2,
                label=":container_t:" in Path("/proc/self/attr/current").read_text(),
                private_net=set(os.listdir("/sys/class/net"))=={"lo"} and
                            not Path("/proc/net/route").read_text().splitlines()[1:],
                mounts=not issues,mount_issues=issues,
                root_ro=bool(os.statvfs("/").f_flag & os.ST_RDONLY),
                **cgroup_checks(Path("/sys/fs/cgroup")),
                workspace=bounded("/work",64*1024**2),temp=bounded("/tmp",128*1024**2),
                canary="HARNESS_CANARY" not in os.environ and not Path(sys.argv[2]).exists())


SKIP={"target","build","dist","__pycache__",".pytest_cache",".agent_notes.md"}


class Unapproved(ValueError):
    """Regular files outside the approved set. Names are data for the host to bound."""


def reportable(name):
    try:
        name.encode()
    except UnicodeError:
        return False
    return name.isprintable() and len(name)<=120


SCRATCH_FILES,SCRATCH_FILE_BYTES,SCRATCH_BYTES=32,65536,262144


def collect(allowed,scratch=False):
    """Approved files as a tree. In scratch mode, other small text files are returned
    separately and the rest are named as dropped instead of failing the snapshot."""
    tree={}
    size=0
    extra=[]
    texts={}
    texts_size=0
    dropped=[]
    def fail(error):
        raise error
    for root,dirs,files in os.walk(".",onerror=fail,followlinks=False):
        kept=[]
        for name in dirs:
            path=Path(root,name)
            info=path.lstat()
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError("link or special file")
            if name not in SKIP:
                kept.append(name)
        dirs[:] = kept
        for name in files:
            path=Path(root,name)
            info=path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1:
                raise ValueError("link or special file")
            if name in SKIP:
                continue
            if str(path) not in allowed:
                # Keep walking so the agent learns every stray name, within a bound.
                extra.append(str(path))
                if len(extra)>512:
                    raise ValueError("too many unapproved files")
                if scratch:
                    text=None
                    if (reportable(str(path)) and info.st_size<=SCRATCH_FILE_BYTES
                            and len(texts)<SCRATCH_FILES and texts_size+info.st_size<=SCRATCH_BYTES):
                        try:
                            text=path.read_bytes().decode()
                        except UnicodeError:
                            text=None
                        if text is not None and "\0" in text:
                            text=None
                    if text is None:
                        dropped.append(str(path))
                    else:
                        texts[str(path)]=[bool(info.st_mode&0o100),text]
                        texts_size+=info.st_size
                continue
            size+=info.st_size
            if size>4*1024**2 or len(tree)>=512:
                raise ValueError("oversized output")
            tree[str(path)]=[bool(info.st_mode&0o100),path.read_bytes().decode()]
    if scratch:
        shown=[name for name in sorted(dropped) if reportable(name)][:8]
        return {"tree":tree,"scratch":texts,"dropped":shown,"more":len(dropped)-len(shown)}
    if extra:
        raise Unapproved(sorted(extra))
    return tree


REQUIRED = set(
    "nonroot caps no_privs seccomp label private_net mounts root_ro cpu memory swap pids workspace temp canary".split()
)


def seed():
    for name,(executable,content) in json.load(sys.stdin).items():
        path=Path(name)
        path.parent.mkdir(parents=True,exist_ok=True)
        with path.open("xb") as f:
            f.write(content.encode())
        path.chmod(0o755 if executable else 0o644)


CARRY_FILES,CARRY_BYTES=8192,48*1024**2


def carry_out(exclude):
    """Write a tar of the workspace files the host does not already hold as text.

    This is how build output and binaries reach the next command's fresh container.
    Only regular files are taken. Statistics go to stderr as one JSON object."""
    kept=size=skipped=0
    with tarfile.open(fileobj=sys.stdout.buffer,mode="w|") as tar:
        for root,dirs,files in os.walk(".",followlinks=False):
            dirs[:]=sorted(d for d in dirs if stat.S_ISDIR(Path(root,d).lstat().st_mode))
            for name in sorted(files):
                path=Path(root,name)
                info=path.lstat()
                if not stat.S_ISREG(info.st_mode) or str(path) in exclude:
                    continue
                if kept>=CARRY_FILES or size+info.st_size>CARRY_BYTES:
                    skipped+=1
                    continue
                member=tarfile.TarInfo(str(path))
                member.size=info.st_size
                member.mode=info.st_mode&0o777
                member.mtime=int(info.st_mtime)
                with path.open("rb") as f:
                    tar.addfile(member,f)
                kept+=1
                size+=info.st_size
    sys.stdout.buffer.flush()
    sys.stderr.write(json.dumps({"files":kept,"bytes":size,"skipped":skipped}))


def carry_in():
    """Restore a carry_out tar into the fresh workspace. Seeded files are never replaced."""
    count=0
    with tarfile.open(fileobj=sys.stdin.buffer,mode="r|") as tar:
        for member in tar:
            parts=Path(member.name).parts
            if (not member.isfile() or not parts or member.name.startswith("/")
                    or ".." in parts or count>=CARRY_FILES):
                continue
            path=Path(*parts)
            try:
                path.parent.mkdir(parents=True,exist_ok=True)
                fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
                with os.fdopen(fd,"wb") as out:
                    shutil.copyfileobj(tar.extractfile(member),out)
                os.chmod(path,member.mode&0o777)
                os.utime(path,(member.mtime,member.mtime))
                count+=1
            except OSError:
                continue
    print(json.dumps({"files":count}))


def inspect_seed():
    checks = inspect()
    if (checks.get("mount_issues") == [] and set(checks) == REQUIRED | {"mount_issues"}
            and all(checks[key] is True for key in REQUIRED)):
        seed()
    return checks


if __name__=="__main__":
    if sys.argv[1]=="inspect":
        print(json.dumps(inspect()))
    elif sys.argv[1]=="inspect_seed":
        print(json.dumps(inspect_seed()))
    elif sys.argv[1]=="seed":
        seed()
    elif sys.argv[1]=="carry_out":
        carry_out(set(json.load(sys.stdin)))
    elif sys.argv[1]=="carry_in":
        carry_in()
    elif sys.argv[1]=="collect":
        spec=json.load(sys.stdin)
        keep=isinstance(spec,dict)
        allowed=set(spec["allowed"] if keep else spec)
        try:
            tree=collect(allowed,keep)
        except Unapproved as exc:
            names=exc.args[0]
            shown=[name for name in names if reportable(name)][:8]
            tree={"error":"invalid_snapshot","unapproved":shown,"more":len(names)-len(shown)}
        except ValueError:
            tree={"error":"invalid_snapshot"}
        print(json.dumps(tree,ensure_ascii=False))
