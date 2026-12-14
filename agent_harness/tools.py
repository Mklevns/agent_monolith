"""Phase 2. One validated call and one provisional workspace per invocation."""
import copy
import json
import threading
import time

from .sandbox import HELPER, TOOL, InvalidSnapshot, checked, collect_workspace
from .schema import Reject, parse, decode, SPECS
from .snapshot import validate, MAX_FILES, path_ok
from .output import Logs, Capture, clip, fits, page, result, wire


def invoke(runner, tree, allowed, tool, args, timeout, capture, deadline):
    """Call inside Runner.lock(). Never expose an unchecked workspace or command to the host."""
    with runner.container(timeout,"/host-secret") as name:
        checked(runner.pod("exec","-i",name,*HELPER,"seed",data=json.dumps(tree).encode()))
        shell = tool=="bash"
        limit = min(timeout,int(deadline-time.monotonic())) if deadline is not None else timeout
        if limit < 1:
            raise Reject("budget_exhausted","No command time remains.")
        r = runner.pod("exec","-i",name,*TOOL,timeout=limit,
                       data=json.dumps([tool,args]).encode(),sink=capture.feed if shell else None)
        r["limit"] = limit
        if r["timeout"]:
            return r,tree
        control = checked(r)
        if not shell:
            response = decode(control)
            if response != {"ok":True}:
                raise Reject(response.get("error","io_error"),"File operation failed.")
        if shell and (capture.exit is None or capture.buffer):
            raise RuntimeError("missing shell exit frame")
        try:
            candidate = collect_workspace(runner, name, allowed)
        except InvalidSnapshot:
            if not shell:
                raise
            code = "discarded_snapshot" if getattr(runner,"benchmark_scope",False) is True else "invalid_tree"
            raise Reject(code,"Rejected shell output. No changes accepted.") from None
    return r,candidate


def snippets(text, positions):
    lines = []
    for pos in positions:
        begin = text.rfind("\n",0,pos)+1
        number = text.count("\n",0,pos)+1
        sample = text[max(begin,pos-60):pos+100].split("\n",1)[0]
        lines.append(f"{number} | {sample}")
    return "\n".join(lines)


def expected_tree(tree, tool, args):
    path = args["path"]
    if tool=="write_file":
        if path in tree:
            raise Reject("already_exists","Use edit_file on the existing file.")
        content = args["content"]
        return {**tree,path:[False,content]},result(bytes_written=len(content.encode()),path=path)
    if path not in tree:
        raise Reject("not_found","Read an existing file or create it with write_file.")
    executable,text = tree[path]
    if tool=="read_file":
        return tree,None
    old,new = args["old"],args["new"]
    first = text.find(old)
    if first < 0:
        guess = text.find(old.split("\n",1)[0][:48])
        raise Reject("no_match","Read the exact text again.\n"+snippets(text,[max(0,guess)]))
    second = text.find(old,first+1)
    if second >= 0:
        raise Reject("ambiguous_match","Include more context.\n"+snippets(text,[first,second]))
    if new == old:
        return tree,result("noop","Replacement is identical.")
    line = text.count("\n",0,first)+1
    edited = text[:first]+new+text[first+len(old):]
    def excerpt(s):
        return s if len(s)<=512 else s[:256]+"…"+s[-256:]
    diff = f"@@ line {line} @@\n-"+excerpt(old).replace("\n","\n-")+"\n+"+excerpt(new).replace("\n","\n+")
    row = result(content=diff,start=line,old_end=line+old.count("\n"),new_end=line+new.count("\n"),
                 truncated=max(len(old),len(new))>512)
    return {**tree,path:[executable,edited]},row


class Session:
    """Hold one M1 runner lock for the session. Only serialized results leave dispatch."""
    def __init__(self, runner, tree, allowed, *, counter=len, deadline=None, logs=None, editable=None):
        self.runner = runner
        self.allowed = frozenset(allowed)
        self.editable = self.allowed if editable is None else frozenset(editable)
        if not self.editable <= self.allowed:
            raise ValueError("unapproved edit scope")
        if len(self.allowed)>MAX_FILES:
            raise ValueError("too many destinations")
        for name in self.allowed:
            path_ok(name)
        self._tree = copy.deepcopy(validate(tree,self.allowed))
        self.counter = counter
        self.deadline = deadline
        self.logs = logs if logs is not None else Logs()
        self.seen = set()
        self.closed = False
        self.failure = None
        self.lock = threading.RLock()

    virtual_notes=False
    specs=SPECS

    @property
    def tree(self):
        with self.lock:
            return copy.deepcopy(self._tree)

    def close(self):
        with self.lock:
            self.logs.entries.clear()
            self.closed = True

    def dispatch(self, raw, specs=None):
        with self.lock:
            try:
                if self.closed:
                    raise Reject("session_closed","Start a new session.")
                key,tool,args = parse(raw,self.seen,self.allowed,notes=self.virtual_notes,
                                      specs=self.specs if specs is None else specs)
                self.seen.add(key)
                if tool in ("write_file","edit_file") and args["path"] not in self.editable and not (self.virtual_notes and args["path"]==".agent_notes.md"):
                    raise Reject("protected_path","This file is read-only.")
                with self.logs.transaction():
                    row,candidate = self.execute(tool,args)
                    if any(candidate.get(p)!=self._tree.get(p) for p in self.allowed-self.editable):
                        raise Reject("protected_path","Discarded changes to read-only files.")
                    if not fits(row,self.counter):
                        raise RuntimeError("result exceeds bounds")
                    encoded = wire(row)
                    self._tree = candidate
                    return encoded
            except Reject as exc:
                row = result("error",str(exc),error_code=exc.code)
            except Exception as exc:
                # Keep the first cause when a bridged call already stopped the session.
                self.failure = self.failure or type(exc).__name__ + ": " + str(exc)[:600]
                # No follow-up execution after an uncertain result or failed teardown.
                self.close()
                row = result("runner_error","Workspace not accepted. Session stopped.",error_code="runner_error")
            return wire(clip(row,self.counter))

    def execute(self,tool,args):
        shell = tool=="bash"
        timeout = min(600,args.get("timeout_s",60))
        if self.deadline is not None:
            timeout = min(timeout,int(self.deadline-time.monotonic()))
        if timeout<1:
            raise Reject("budget_exhausted","No command time remains.")
        if tool=="read_file" and args["path"].startswith("log://"):
            return self.logs.read(args,self.counter),self._tree
        if not shell:
            expected,row = expected_tree(self._tree,tool,args)
            try:
                validate(expected,self.allowed)
            except ValueError:
                raise Reject("invalid_tree","Check path conflicts, size and file type.") from None
            if tool=="read_file":
                row = page(expected[args["path"]][1],args,self.counter)
            if row["status"]=="noop":
                return row,self._tree
        capture = Capture(self.logs) if shell else None
        r,after = invoke(self.runner,self._tree,self.allowed,tool,args,timeout,capture,self.deadline)
        if shell:
            row = capture.finish(r["timeout"],r["seconds"],r["limit"],after!=self._tree,self.counter)
        elif r["timeout"]:
            return result("timeout","File operation discarded.",effective_timeout_s=r["limit"]),self._tree
        elif after != expected:
            raise RuntimeError("unexpected file changes")
        else:
            row["workspace_changed"] = after != self._tree
        return clip(row,self.counter),after
