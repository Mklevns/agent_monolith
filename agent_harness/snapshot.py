"""Strict text-only Git snapshots and independent patch verification."""
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
from tempfile import TemporaryDirectory

MAX_BYTES = 4 * 1024**2
MAX_FILES = 512
SKIP = {"target", "__pycache__", ".agent_notes.md", ".pytest_cache", "build", "dist"}
BLOCK = {".git", ".gitattributes", ".gitmodules", ".gitconfig", ".ssh", ".aws",
         ".netrc", ".gnupg", ".cargo", ".env", "credentials", "id_rsa", "id_ed25519"}


def path_ok(name):
    if not isinstance(name, str) or len(name) > 240 or len(name.split('/')) > 16:
        raise ValueError("invalid path")
    for part in name.split("/"):
        if (not re.fullmatch(r"[A-Za-z0-9_.-]+", part) or part in (".","..")
                or part.lower() in BLOCK or part in SKIP
                or part.lower().startswith(".env.") or part.lower().endswith((".key",".pem",".log",".gguf"))):
            raise ValueError("unsafe or excluded path: "+repr(name))


def validate(tree, allowed):
    if type(tree) is not dict or len(tree)>MAX_FILES or not set(tree)<=set(allowed):
        raise ValueError("unexpected destination or file count")
    size = 0
    for name, item in tree.items():
        path_ok(name)
        if type(item) is not list or len(item)!=2 or type(item[0]) is not bool or type(item[1]) is not str:
            raise ValueError("invalid entry")
        text = item[1]
        size += len(text.encode())
        if size>MAX_BYTES or "\0" in text or text.startswith("version https://git-lfs.github.com/spec/"):
            raise ValueError("oversize, binary or LFS content")
        if any("/".join(name.split("/")[:i]) in tree for i in range(1,len(name.split("/")))):
            raise ValueError("path conflict")
    return tree


def read_tree(root, allowed):
    # Only called on private, quiescent copies after the writer exits.
    result = {}
    total = 0
    def visit(folder, prefix=""):
        nonlocal total
        with os.scandir(folder) as it:
            for entry in it:
                if not prefix and entry.name == ".git" and entry.is_dir(follow_symlinks=False):
                    continue
                key = prefix+entry.name
                path_ok(key)
                info = entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    visit(entry.path,key+"/")
                elif stat.S_ISREG(info.st_mode) and info.st_nlink==1:
                    total += info.st_size
                    if total>MAX_BYTES or len(result)>=MAX_FILES or key not in allowed:
                        raise ValueError("size or destination")
                    result[key]=[bool(info.st_mode & 0o100),Path(entry.path).read_bytes().decode()]
                else:
                    raise ValueError("special file or link")
    visit(root)
    return validate(result,allowed)


def git(root,*args,data=b"",extra=None):
    env=dict(PATH="/usr/bin:/bin",HOME="/nonexistent",LC_ALL="C",GIT_CONFIG_NOSYSTEM="1",
             GIT_CONFIG_GLOBAL="/dev/null",GIT_ATTR_NOSYSTEM="1",GIT_NO_REPLACE_OBJECTS="1",
             GIT_TERMINAL_PROMPT="0",GIT_OPTIONAL_LOCKS="0",GIT_NO_LAZY_FETCH="1")
    return subprocess.run(["/usr/bin/git","-c","core.hooksPath=/dev/null","-c","core.fsmonitor=false",
                           "-c","protocol.allow=never",*args],cwd=root,input=data,
                          env=env | (extra or {}),capture_output=True,check=True,timeout=30).stdout


def init(root):
    git(root,"init","--quiet","--template=","-b","main")


def materialize(root,tree):
    validate(tree,tree)
    for name,(executable,content) in tree.items():
        path=root/name
        path.parent.mkdir(parents=True,exist_ok=True)
        with path.open("xb") as f:
            f.write(content.encode())
        path.chmod(0o755 if executable else 0o644)


def commit(root):
    git(root,"add","--all")
    git(root,"-c","user.name=Fixture","-c","user.email=fixture@example.invalid",
        "commit","-qm","fixture",extra={"GIT_AUTHOR_DATE":"2025-01-01T00:00:00Z",
                                      "GIT_COMMITTER_DATE":"2025-01-01T00:00:00Z"})
    return git(root,"rev-parse","HEAD").decode().strip()


def snapshot(root,rev,approved):
    """Read an ordinary local Git checkout. Never checkout, run filters or consult its hooks."""
    root=Path(root).resolve()
    meta=root/".git"
    if not re.fullmatch("[a-f0-9]{40}",rev) or not meta.is_dir() or meta.is_symlink():
        raise ValueError("require ordinary SHA-1 checkout and full commit")
    for name in approved:
        path_ok(name)
    if not approved or len(approved)>MAX_FILES:
        raise ValueError("explicit input list required")
    # Use a separate Git dir to ignore repository-local commands, attributes and settings.
    with TemporaryDirectory() as td:
        private=Path(td)
        init(private)
        if any((meta/n).is_symlink() for n in ("index","objects")):
            raise ValueError("unsupported index or object store")
        env={"GIT_OBJECT_DIRECTORY":str(meta/"objects"),"GIT_WORK_TREE":str(root)}
        index=private/".git/index"
        index.write_bytes((meta/"index").read_bytes())
        if git(root,"rev-parse","--verify","HEAD").strip().decode()!=rev:
            raise ValueError("requested commit must match HEAD")
        def query(*args):
            return git(private,*args,extra=env)
        # Ignore stat-cache shortcuts by comparing the actual bytes of tracked files.
        if query("diff-index","--cached","--no-ext-diff","--no-textconv","--name-only",rev,"--"):
            raise ValueError("staged changes; use a clean checkout")
        entries=query("ls-tree","-rz","-l",rev).split(b"\0")
        tree={}
        total=0
        for line in filter(None,entries):
            header,raw=line.split(b"\t",1)
            mode,kind,oid,length=header.split()
            if mode not in (b"100644",b"100755") or kind!=b"blob":
                raise ValueError("symlinks and submodules unsupported")
            name=raw.decode()
            file=root/name
            if any(p.is_symlink() for p in [file,*file.parents] if p!=root and root in p.parents):
                raise ValueError("linked path")
            if not file.is_file() or file.stat().st_size!=int(length) or bool(file.stat().st_mode&0o100)!=(mode==b"100755"):
                raise ValueError("dirty checkout: "+name)
            if query("hash-object","--no-filters","--",str(file)).strip()!=oid:
                raise ValueError("dirty checkout: "+name)
            if name in approved:
                path_ok(name)
                total+=int(length)
                if total>MAX_BYTES:
                    raise ValueError("snapshot too large")
                tree[name]=[mode==b"100755",query("cat-file","blob",oid.decode()).decode()]
        untracked=query("ls-files","--others","-z","--").split(b"\0")
        if any(untracked):
            raise ValueError("untracked files; use clean checkout: "+repr(untracked[:10]))
        if set(tree)!=set(approved):
            raise ValueError("missing approved paths")
        return validate(tree,approved)


def manifest(tree):
    return {k:{"executable":x,"sha256":hashlib.sha256(s.encode()).hexdigest()}
            for k,(x,s) in sorted(tree.items())}


def export(before,after,allowed):
    validate(before,allowed)
    validate(after,allowed)
    with TemporaryDirectory() as td:
        root=Path(td)
        init(root)
        materialize(root,before)
        git(root,"add","--all")
        base=git(root,"write-tree").decode().strip()
        for name in before:
            (root/name).unlink()
        parents={parent for name in before for parent in Path(name).parents if parent!=Path(".")}
        for parent in sorted(parents,key=lambda path:len(path.parts),reverse=True):
            (root/parent).rmdir()
        materialize(root,after)
        git(root,"add","--all")
        patch=git(root,"diff","--cached","--no-renames","--no-ext-diff","--no-textconv",
                  "--no-color","--full-index",base,"--")
    with TemporaryDirectory() as td:
        clean=Path(td)
        init(clean)
        materialize(clean,before)
        if patch:
            git(clean,"apply","--whitespace=nowarn","-",data=patch)
        if read_tree(clean,allowed)!=after:
            raise ValueError("independent patch verification failed")
    return patch
