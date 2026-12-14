"""Standalone helper packaged in /opt. Only the bash operation interprets shell syntax."""
import errno
import json
import os
import secrets
import selectors
import stat
import struct
import subprocess
import sys
from contextlib import contextmanager


@contextmanager
def parent(path, create):
    parts = path.split("/")
    if any(p in ("", ".", "..") for p in parts):
        raise ValueError("unsafe_path")
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    fd = os.open(".", flags)
    try:
        for part in parts[:-1]:
            if create:
                try:
                    os.mkdir(part, 0o755, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd, parts[-1]
    finally:
        os.close(fd)


def publish(fd, name, data, mode, create):
    temp = ".m2-" + secrets.token_hex(16)
    handle = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                     0o600, dir_fd=fd)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        if create:
            os.link(temp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
        else:
            os.replace(temp, name, src_dir_fd=fd, dst_dir_fd=fd)
    finally:
        try:
            os.unlink(temp, dir_fd=fd)
        except FileNotFoundError:
            pass
    os.fsync(fd)


def file_op(tool, args):
    create = tool == "write_file"
    if tool not in ("read_file", "edit_file", "write_file"):
        raise ValueError("unknown_tool")
    with parent(args["path"], create) as (fd, name):
        if create:
            publish(fd, name, args["content"].encode(), 0o644, True)
            return
        handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(handle, "rb") as stream:
            st = os.fstat(stream.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise ValueError("unsafe_path")
            if st.st_size > 4194304:
                raise ValueError("too_large")
            data = stream.read(4194305)
            if b"\0" in data or len(data) > 4194304:
                raise ValueError("invalid_text")
            data.decode("utf-8")
        if tool == "read_file":
            return
        old, new = args["old"].encode(), args["new"].encode()
        pos = data.find(old)
        if not old or pos < 0 or data.find(old, pos+1) >= 0:
            raise ValueError("match_conflict")
        if old != new:
            publish(fd, name, data.replace(old, new, 1), st.st_mode & 0o777, False)


def frame(kind, data):
    sys.stdout.buffer.write(struct.pack(">BI", kind, len(data)) + data)
    sys.stdout.buffer.flush()


def run_child(argv, *, announce=False):
    # Child stdout/stderr are distinct pipes. Only this wrapper writes protocol frames.
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env={"PATH":"/usr/bin:/bin", "HOME":"/tmp",
                                                       "LANG":"C.UTF-8"}) as p:
        if announce:
            frame(4, b"started")
        with selectors.DefaultSelector() as sel:
            sel.register(p.stdout, selectors.EVENT_READ, 1)
            sel.register(p.stderr, selectors.EVENT_READ, 2)
            while sel.get_map():
                for key, _ in sel.select():
                    data = os.read(key.fd, 32768)
                    if data:
                        frame(key.data, data)
                    else:
                        sel.unregister(key.fileobj)
        frame(3, struct.pack(">i", p.wait()))


if __name__ == "__main__":
    tool, args = json.load(sys.stdin)
    if tool == "bash":
        run_child(["/usr/bin/bash", "--noprofile", "--norc", "-o", "pipefail", "-c", args["command"]])
    elif tool == "verify":
        run_child(args["argv"], announce=True)
    else:
        try:
            file_op(tool, args)
        except OSError as exc:
            print(json.dumps({"error": {errno.EEXIST:"already_exists", errno.EACCES:"denied",
                  errno.EPERM:"denied", errno.ENOENT:"not_found", errno.ENOTDIR:"unsafe_path",
                  errno.ELOOP:"unsafe_path"}.get(exc.errno,"io_error")}))
        except ValueError:
            print('{"error":"invalid_file"}')
        else:
            print('{"ok":true}')
