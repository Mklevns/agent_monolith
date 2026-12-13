"""Runs inside the immutable image only, via /usr/bin/python3 -I -B."""
import json
import os
from pathlib import Path
import stat
import sys


def mount_issues(mounts, secrets_present, devices):
    # Report only container destinations, never mount sources, options or secret contents.
    known={"/","/work","/tmp","/proc","/dev","/sys","/run/.containerenv",
           "/etc/hostname","/etc/hosts","/etc/resolv.conf"}
    rejected=[{"unexpected_mount":m[4],"filesystem":m[m.index("-")+1]}
              for m in mounts if m[4] not in known
              and not m[4].startswith(("/proc/","/dev/","/sys/"))]
    if secrets_present:
        rejected.append({"forbidden_path":"/run/secrets"})
    rejected.extend({"forbidden_device":str(dev)} for dev in devices)
    return rejected


def inspect():
    status=dict(line.split(":",1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
    mounts=[s.split() for s in Path("/proc/self/mountinfo").read_text().splitlines()]
    issues=mount_issues(mounts,os.path.lexists("/run/secrets"),Path("/dev").glob("nvidia*"))
    def cg(name):
        return Path("/sys/fs/cgroup",name).read_text().strip()
    quota,period=map(int,cg("cpu.max").split())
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
                cpu=0<quota<=2*period, memory=0<int(cg("memory.max"))<=1024**3,
                swap=cg("memory.swap.max")=="0",pids=0<int(cg("pids.max"))<=64,
                workspace=bounded("/work",64*1024**2),temp=bounded("/tmp",128*1024**2),
                canary="HARNESS_CANARY" not in os.environ and not Path(sys.argv[2]).exists())


def collect(allowed):
    tree={}
    size=0
    def fail(error):
        raise error
    for root,dirs,files in os.walk(".",onerror=fail,followlinks=False):
        for name in dirs+files:
            path=Path(root,name)
            info=path.lstat()
            if stat.S_ISDIR(info.st_mode):
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1:
                raise ValueError("link or special file")
            if any(x in {"target","build","dist","__pycache__",".pytest_cache",".agent_notes.md"} for x in path.parts):
                continue
            size+=info.st_size
            if str(path) not in allowed or size>4*1024**2 or len(tree)>=512:
                raise ValueError("unapproved or oversized output")
            tree[str(path)]=[bool(info.st_mode&0o100),path.read_bytes().decode()]
    return tree


if __name__=="__main__":
    if sys.argv[1]=="inspect":
        print(json.dumps(inspect()))
    elif sys.argv[1]=="seed":
        for name,(executable,content) in json.load(sys.stdin).items():
            path=Path(name)
            path.parent.mkdir(parents=True,exist_ok=True)
            with path.open("xb") as f:
                f.write(content.encode())
            path.chmod(0o755 if executable else 0o644)
    elif sys.argv[1]=="collect":
        print(json.dumps(collect(set(json.load(sys.stdin))),ensure_ascii=False))
