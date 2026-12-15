"""One validated call and one provisional workspace per invocation."""

import copy
import json
import re
import threading
import time
from collections.abc import Callable, Collection

from .common import Clock, Record, Tree
from .output import Capture, Logs, clip, fits, limits, page, result, wire
from .sandbox import (
    TOOL,
    InvalidSnapshot,
    Runner,
    carry_in,
    carry_out,
    checked,
    collect_workspace,
    scratch_ok,
)
from .schema import SPECS, Reject, decode, parse
from .snapshot import MAX_FILES, path_ok, validate


def invoke(
    runner: Runner,
    tree: Tree,
    allowed: Collection[str],
    tool: str,
    args: Record,
    timeout: int,
    capture: Capture | None,
    deadline: float | None,
    clock: Clock = time.monotonic,
    scratch: Tree | None = None,
    carry: bytes | None = None,
) -> tuple[Record, Tree]:
    """Call inside Runner.lock(). Never expose an unchecked workspace or command to the host.

    With scratch (shell only), the session's scratch files are seeded beside the tree and
    the files the command leaves outside the approved set come back in execution["scratch"]
    instead of invalidating the snapshot.

    With carry (shell only), the previous command's other workspace files (build output,
    binaries) are restored first, and this command's are returned in execution["carry"].
    The archive is opaque to the host and best effort: a failure drops it, nothing else."""
    seed = tree if scratch is None else {**tree, **scratch}
    with runner.container(timeout, "/host-secret", seed_tree=seed) as name:
        if carry:
            try:
                carry_in(runner, name, carry)
            except Exception:
                carry = b""

        def keep_workspace(names):
            if carry is None:
                return
            try:
                execution["carry"] = carry_out(runner, name, set(allowed) | set(names))
            except Exception:
                execution["carry"] = (b"", dict(files=0, bytes=0, skipped=0, failed=True))

        shell = tool == "bash"
        if shell != (capture is not None):
            raise ValueError("only shell commands require framed capture")
        limit = min(timeout, int(deadline - clock())) if deadline is not None else timeout
        if limit < 1:
            raise Reject("budget_exhausted", "No command time remains.")
        execution = runner.pod(
            "exec",
            "-i",
            name,
            *TOOL,
            timeout=limit,
            data=json.dumps([tool, args]).encode(),
            sink=capture.feed if capture is not None else None,
        )
        execution["limit"] = limit
        if execution["timeout"]:
            return execution, tree
        control = checked(execution)
        if not shell:
            response = decode(control)
            if response != {"ok": True}:
                raise Reject(response.get("error", "io_error"), "File operation failed.")
        if capture is not None and (capture.exit is None or capture.buffer):
            raise RuntimeError("missing shell exit frame")
        try:
            if scratch is None:
                candidate = collect_workspace(runner, name, allowed)
            else:
                candidate, kept, dropped, more = collect_workspace(runner, name, allowed, True)
                execution.update(scratch=kept, dropped=(dropped, more))
                keep_workspace(kept)
        except InvalidSnapshot as invalid:
            if not shell:
                raise
            code = (
                "discarded_snapshot"
                if getattr(runner, "benchmark_scope", False) is True
                else "invalid_tree"
            )
            # The command finished. Keep its output and report why its changes were dropped.
            execution["discard"] = (code, discard_message(invalid))
            keep_workspace(scratch or {})
            return execution, tree
    return execution, candidate


DISCARDED = "The command ran, but its file changes were discarded. Earlier edits are intact."


def discard_message(invalid: InvalidSnapshot) -> str:
    """Tell the agent why a shell snapshot was discarded so it can avoid repeating it."""
    if not invalid.unapproved:
        return DISCARDED + " It left the workspace in a state that cannot be saved."
    more = f" and {invalid.more} more" if invalid.more else ""
    return (
        DISCARDED
        + " It left files outside the approved set: "
        + ", ".join(invalid.unapproved)
        + more
        + ". Write build and scratch "
        "output under target/ or /tmp, then run the command again."
    )


def read_only_message(paths: list[str]) -> str:
    more = f" and {len(paths) - 8} more" if len(paths) > 8 else ""
    return (
        DISCARDED
        + " It changed read-only files: "
        + ", ".join(paths[:8])
        + more
        + ". Use a command that leaves them unchanged."
    )


def discarded(row: Record, code: str, notice: str) -> Record:
    """Turn a finished shell result into a discard error that still shows the command's output."""
    label = f"exit {row['exit_code']}"
    output = row["content"]
    shown = (
        f"\nCommand output ({label}):\n{output}" if output.strip() else f"\nNo output ({label})."
    )
    return dict(
        row, status="error", error_code=code, workspace_changed=False, content=notice + shown
    )


def snippets(text: str, positions: list[int]) -> str:
    lines = []
    for pos in positions:
        begin = text.rfind("\n", 0, pos) + 1
        number = text.count("\n", 0, pos) + 1
        sample = text[max(begin, pos - 60) : pos + 100].split("\n", 1)[0]
        lines.append(f"{number} | {sample}")
    return "\n".join(lines)


def crlf_only(text: str) -> bool:
    """True when every newline in text is part of a CRLF pair."""
    return "\r\n" in text and text.count("\r\n") == text.count("\n")


def match_line_endings(tree: Tree, tool: str, args: Record) -> Record:
    """Translate an LF edit to CRLF when the target file consistently uses CRLF.

    Models write LF. An exact match against a CRLF file would otherwise always miss.
    The translated arguments are used for both the expected tree and the sandboxed edit.
    """
    if tool != "edit_file" or args["path"] not in tree:
        return args
    text = tree[args["path"]][1]
    old = args["old"]
    if old in text or "\r" in old or "\n" not in old or not crlf_only(text):
        return args

    def to_crlf(value: str) -> str:
        return value.replace("\r\n", "\n").replace("\n", "\r\n")

    return {**args, "old": to_crlf(old), "new": to_crlf(args["new"])}


def _squash_blanks(value: str) -> str:
    """Collapse runs of spaces and tabs and drop trailing blanks on each line."""
    lines = value.replace("\r\n", "\n").split("\n")
    return "\n".join(re.sub(r"[ \t]+", " ", line).rstrip() for line in lines)


_ESCAPES = {"\\": "\\", '"': '"', "'": "'", "n": "\n", "t": "\t"}


def _unescape(value: str) -> str:
    """Undo one level of string-literal escaping: \\\\, \\", \\', \\n and \\t."""
    return re.sub(r"\\([\\\"'nt])", lambda m: _ESCAPES[m.group(1)], value)


def _first_difference(text: str, old: str) -> str:
    """Point at the first line of old that departs from the file it otherwise lines up with."""
    want = old.replace("\r\n", "\n").split("\n")
    have = text.replace("\r\n", "\n").split("\n")
    base = None
    # Line old text up with the file by its first line that occurs exactly once there.
    for index, line in enumerate(want):
        if not line.strip():
            continue
        hits = [i for i, row in enumerate(have) if row.strip() == line.strip()]
        if len(hits) == 1 and hits[0] >= index:
            base = hits[0] - index
            break
    if base is None:
        return ""
    for index, line in enumerate(want):
        at = base + index
        if at >= len(have):
            return f" Your old text runs past the end of the file after line {len(have)}."
        if line.rstrip() != have[at].rstrip():
            return (
                f" Your old text lines up with the file at line {base + 1} but differs at"
                f" line {at + 1}. The file has {clip_line(have[at])!r}."
                f" You wrote {clip_line(line)!r}."
            )
    return ""


_LINE_NUMBER = re.compile(r"^ *\d+ \| ?")


def _strip_line_numbers(value: str) -> str:
    """Drop read_file's "N | " prefixes when every non-blank line carries one."""
    lines = value.split("\n")
    if not all(_LINE_NUMBER.match(line) for line in lines if line.strip()):
        return value
    return "\n".join(_LINE_NUMBER.sub("", line, count=1) for line in lines)


_REPAIRS = (
    (_unescape, "undid one level of string escaping"),
    (_strip_line_numbers, "removed copied read_file line numbers"),
    (
        lambda v: _unescape(_strip_line_numbers(v)),
        "removed copied read_file line numbers and undid string escaping",
    ),
)


def _blank_tolerant_span(text: str, old: str) -> str | None:
    """Return the file's exact text for old when they differ only in trailing blanks.

    old must span at least two lines and line up with exactly one run of file lines: the
    first line may be the tail of a file line and the last its head, ignoring trailing
    spaces and tabs.
    """
    want = [line.rstrip(" \t") for line in old.split("\n")]
    if len(want) < 2 or not want[0]:
        return None
    lines = text.split("\n")
    starts, pos = [], 0
    for line in lines:
        starts.append(pos)
        pos += len(line) + 1
    found = []
    for i in range(len(lines) - len(want) + 1):
        have = [line.rstrip(" \t") for line in lines[i : i + len(want)]]
        if have[0].endswith(want[0]) and have[-1].startswith(want[-1]) and have[1:-1] == want[1:-1]:
            found.append(i)
            if len(found) > 1:
                return None
    if not found:
        return None
    i = found[0]
    begin = starts[i] + len(lines[i].rstrip(" \t")) - len(want[0])
    end = starts[i + len(want) - 1] + len(want[-1])
    return text[begin:end]


def _looks_escaped(value: str) -> bool:
    return '\\"' in value or "\\'" in value or ("\\n" in value and "\n" not in value)


def _compiles(path: str, source: str) -> bool:
    try:
        compile(source, path, "exec", dont_inherit=True)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    return True


def _choose_new(path: str, text: str, old: str, new: str, fixed: str) -> str | None:
    """Pick the new text for a repaired edit, or None to refuse the repair.

    The same fix as old is applied to new only when new looks escaped too. For Python files
    a repair must not turn a compiling file into one that does not compile.
    """
    options = [fixed, new] if _looks_escaped(new) else [new, fixed]
    if fixed == new:
        options = [new]
    if not path.endswith(".py") or not _compiles(path, text):
        return options[0]
    return next((o for o in options if _compiles(path, text.replace(old, o, 1))), None)


def repair_edit(tree: Tree, tool: str, args: Record) -> tuple[Record, str]:
    """Repair an edit whose old text misses only because of escaping, line numbers or blanks.

    The repair applies only when the repaired old text occurs exactly once. The new text gets
    the same fix only when it needs it, and a Python file must still compile afterwards.
    Edits that already match are untouched.
    """
    if tool != "edit_file" or args["path"] not in tree:
        return args, ""
    path = args["path"]
    text = tree[path][1]
    if crlf_only(text):
        text = text.replace("\r\n", "\n")
    old, new = args["old"], args["new"]
    if old in text:
        return args, ""
    tried = [(lambda v: v, "")]
    tried += [(fix, label) for fix, label in _REPAIRS]
    found = None
    for fix, label in tried:
        repaired = fix(old)
        if label and repaired != old and repaired.strip() and text.count(repaired) == 1:
            found = fix, label, repaired
            break
    else:
        for fix, label in tried:
            exact = _blank_tolerant_span(text, fix(old))
            if exact is not None and text.count(exact) == 1:
                label = (label + " and " if label else "") + "matched trailing spaces to the file"
                found = fix, label, exact
                break
    if found is None:
        return args, ""
    fix, label, repaired = found
    chosen = _choose_new(path, text, repaired, new, fix(new))
    if chosen is None:
        return args, ""
    return {**args, "old": repaired, "new": chosen}, _repair_note(label)


def _repair_note(label: str) -> str:
    return (
        f"Your old text did not match, so the harness {label} before applying the edit."
        " Next time pass text exactly as read_file shows it, without escaping or line"
        " numbers. "
    )


def clip_line(line: str, limit: int = 120) -> str:
    return line if len(line) <= limit else line[:limit] + "..."


def mismatch_reason(text: str, old: str) -> str:
    """Name the likely reason an edit's old text missed, when it is a known near miss."""
    if old.replace("\r\n", "\n") in text.replace("\r\n", "\n"):
        return ""  # Only line endings differ; the CRLF note covers it.
    squashed_text = _squash_blanks(text)
    candidates: list[tuple[str, list[str]]] = [(old, [])]
    numbered = _strip_line_numbers(old)
    if numbered != old:
        candidates.append((numbered, ["numbers"]))
    unescaped = _unescape(numbered)
    if unescaped != numbered:
        causes = ["numbers", "escapes"] if numbered != old else ["escapes"]
        candidates.append((unescaped, causes))
    for value, causes in candidates:
        if causes and value in text:
            break
        squashed = _squash_blanks(value).strip()
        if squashed and squashed in squashed_text:
            causes = [*causes, "blanks"]
            break
    else:
        return _first_difference(text, unescaped) or _first_difference(text, old)
    parts = []
    if "numbers" in causes:
        parts.append(
            "Your old text includes the 'N | ' line numbers from read_file output; leave them out."
        )
    if "escapes" in causes:
        parts.append(
            'Your old text is escaped like a string literal (for example \\n, \\" or'
            " \\\\) where the file has real newlines, quotes and single backslashes."
            " Pass the text exactly as read_file shows it, without escaping."
        )
    if "blanks" in causes:
        parts.append(
            ("It also differs" if parts else "Your old text differs from the file only")
            + " in spaces, tabs or trailing blanks. Copy the indentation and spacing exactly."
        )
    return " " + " ".join(parts)


def expected_tree(tree, tool, args):
    path = args["path"]
    if tool == "write_file":
        if path in tree:
            raise Reject("already_exists", "Use edit_file on the existing file.")
        content = args["content"]
        return {**tree, path: [False, content]}, result(
            bytes_written=len(content.encode()), path=path
        )
    if path not in tree:
        raise Reject("not_found", "Read an existing file or create it with write_file.")
    executable, text = tree[path]
    if tool == "read_file":
        return tree, None
    old, new = args["old"], args["new"]
    first = text.find(old)
    if first < 0:
        anchor = next((line.strip()[:48] for line in old.splitlines() if line.strip()), "")
        guess = text.find(anchor) if anchor else -1
        hint = "\n" + snippets(text, [guess]) if guess >= 0 else ""
        if "\r\n" in text and "\n" in old and "\r\n" not in old:
            mixed = "" if crlf_only(text) else " mixed with LF"
            hint = f" This file uses CRLF (\\r\\n) line endings{mixed}." + hint
        hint = mismatch_reason(text, old) + hint
        raise Reject("no_match", "Read the exact text again." + hint)
    second = text.find(old, first + 1)
    if second >= 0:
        # Count overlaps as well, e.g. "aa" occurs three times in "aaaa".
        hits, pos = 2, second
        while (pos := text.find(old, pos + 1)) >= 0:
            hits += 1
        raise Reject(
            "ambiguous_match",
            f"{hits} matches. Include more context.\n" + snippets(text, [first, second]),
        )
    if new == old:
        return tree, result(
            "noop",
            "No change. The file already contains this exact text, so this edit is already "
            "applied. Do not send it again. Go on to the next step.",
        )
    line = text.count("\n", 0, first) + 1
    edited = text[:first] + new + text[first + len(old) :]

    def excerpt(fragment):
        return fragment if len(fragment) <= 512 else fragment[:256] + "…" + fragment[-256:]

    diff = (
        f"@@ line {line} @@\n-"
        + excerpt(old).replace("\r\n", "\n").replace("\n", "\n-")
        + "\n+"
        + excerpt(new).replace("\r\n", "\n").replace("\n", "\n+")
    )
    row = result(
        content=diff,
        start=line,
        old_end=line + old.count("\n"),
        new_end=line + new.count("\n"),
        truncated=max(len(old), len(new)) > 512,
    )
    return {**tree, path: [executable, edited]}, row


class Session:
    """Hold one M1 runner lock for the session. Only serialized results leave dispatch."""

    def __init__(
        self,
        runner: Runner,
        tree: Tree,
        allowed: Collection[str],
        *,
        sandbox_file_ops: bool = True,
        counter: Callable[[str], int] = len,
        deadline: float | None = None,
        logs: Logs | None = None,
        editable: Collection[str] | None = None,
        clock: Clock = time.monotonic,
        special: Collection[str] | None = None,
        scratch: bool = False,
    ) -> None:
        self.sandbox_file_ops = sandbox_file_ops
        self.runner = runner
        self.allowed = frozenset(allowed)
        self.editable = self.allowed if editable is None else frozenset(editable)
        if not self.editable <= self.allowed:
            raise ValueError("unapproved edit scope")
        if len(self.allowed) > MAX_FILES:
            raise ValueError("too many destinations")
        for name in self.allowed:
            path_ok(name)
        self._tree = copy.deepcopy(validate(tree, self.allowed))
        self.counter = counter
        self.special = tuple(special) if special else None
        # Session-only files outside the approved set. None when the feature is off.
        self.scratch: Tree | None = {} if scratch else None
        # Build output and binaries carried between shell commands, with scratch on.
        self.carry: bytes | None = b"" if scratch else None
        self.deadline = deadline
        self.clock = clock
        self.logs = logs if logs is not None else Logs()
        self.seen: set[str] = set()
        self.closed = False
        self.failure: str | None = None
        self.lock = threading.RLock()

    virtual_notes = False
    specs = SPECS

    @property
    def tree(self) -> Tree:
        with self.lock:
            return copy.deepcopy(self._tree)

    def close(self) -> None:
        with self.lock:
            self.logs.entries.clear()
            if self.carry is not None:
                self.carry = b""
            self.closed = True

    def dispatch(self, raw: str, specs=None) -> str:
        with self.lock:
            try:
                if self.closed:
                    raise Reject("session_closed", "Start a new session.")
                key, tool, args = parse(
                    raw,
                    self.seen,
                    self.allowed,
                    notes=self.virtual_notes,
                    specs=self.specs if specs is None else specs,
                    scratch=self.scratch,
                )
                self.seen.add(key)
                if (
                    tool in ("write_file", "edit_file")
                    and args["path"] not in self.editable
                    and not (self.virtual_notes and args["path"] == ".agent_notes.md")
                    and not self.is_scratch(args["path"])
                ):
                    raise Reject("protected_path", "This file is read-only.")
                note = ""
                if tool == "edit_file":
                    target = self.scratch if self.is_scratch(args["path"]) else self._tree
                    args, note = repair_edit(target or {}, tool, args)
                with self.logs.transaction():
                    row, candidate = self.execute(tool, args)
                    if note and row.get("status") == "ok":
                        row = dict(row, content=note + str(row.get("content") or ""))
                    if any(
                        candidate.get(path) != self._tree.get(path)
                        for path in self.allowed - self.editable
                    ):
                        raise Reject("protected_path", "Discarded changes to read-only files.")
                    if not fits(row, self.counter):
                        raise RuntimeError("result exceeds bounds")
                    encoded = wire(row, self.special)
                    self._tree = candidate
                    return encoded
            except Reject as exc:
                row = result("error", str(exc), error_code=exc.code)
            except Exception as exc:
                # Keep the first cause when a bridged call already stopped the session.
                self.failure = self.failure or type(exc).__name__ + ": " + str(exc)[:600]
                # No follow-up execution after an uncertain result or failed teardown.
                self.close()
                row = result(
                    "runner_error",
                    "Workspace not accepted. Session stopped.",
                    error_code="runner_error",
                )
            return wire(clip(row, self.counter), self.special)

    def is_scratch(self, path: str) -> bool:
        """True for a path this session may use as a scratch file."""
        return self.scratch is not None and path not in self.allowed

    def scratch_op(self, tool: str, args: Record) -> tuple[Record, Tree]:
        """read_file, write_file or edit_file on a scratch file. Host-side, like any text edit."""
        assert self.scratch is not None
        self.command_timeout(args)
        changed, row = expected_tree(
            self.scratch, tool, match_line_endings(self.scratch, tool, args)
        )
        if tool == "read_file":
            return page(self.scratch[args["path"]][1], args, self.counter), self._tree
        try:
            validate({**self._tree, **changed}, self.allowed | set(changed))
            scratch_ok(changed)
        except ValueError:
            raise Reject(
                "scratch_limit",
                "Scratch files are limited to 32 files and 256 KiB of text, and may not "
                "conflict with approved paths.",
            ) from None
        self.scratch = changed
        if tool == "write_file":
            row = dict(
                row,
                content="Scratch file created. It lasts for this session and is not part "
                "of your patch. Shell commands can use it.",
            )
        return clip(dict(row, scratch=True), self.counter), self._tree

    def command_timeout(self, args: Record) -> int:
        timeout = min(600, args.get("timeout_s", 60))
        if self.deadline is not None:
            timeout = min(timeout, int(self.deadline - self.clock()))
        if timeout < 1:
            raise Reject("budget_exhausted", "No command time remains.")
        return timeout

    def execute(self, tool: str, args: Record) -> tuple[Record, Tree]:
        shell = tool == "bash"
        timeout = self.command_timeout(args)
        if tool == "read_file" and args["path"].startswith("log://"):
            return self.logs.read(args, self.counter), self._tree
        if not shell and self.is_scratch(args["path"]):
            return self.scratch_op(tool, args)
        if not shell:
            args = match_line_endings(self._tree, tool, args)
            expected, row = expected_tree(self._tree, tool, args)
            if tool == "read_file":
                return page(expected[args["path"]][1], args, self.counter), self._tree
            try:
                validate(expected, self.allowed)
            except ValueError:
                raise Reject("invalid_tree", "Check path conflicts, size and file type.") from None
            if row["status"] == "noop":
                return row, self._tree
            if not self.sandbox_file_ops and tool in ("edit_file", "write_file"):
                self.command_timeout(args)
                return clip(
                    dict(row, workspace_changed=expected != self._tree), self.counter
                ), expected
        capture = Capture(self.logs, tail_limit=0, chars=limits(self.counter)[0]) if shell else None
        execution, after = invoke(
            self.runner,
            self._tree,
            self.allowed,
            tool,
            args,
            timeout,
            capture,
            self.deadline,
            self.clock,
            scratch=self.scratch if shell else None,
            carry=self.carry if shell else None,
        )
        if capture is not None:
            discard = execution.get("discard")
            restored: list[str] = []
            if discard is None:
                touched = sorted(
                    path
                    for path in self.allowed - self.editable
                    if after.get(path) != self._tree.get(path)
                )
                if touched and self.scratch is not None:
                    # Put the read-only files back and accept the rest of the command.
                    after = {k: v for k, v in after.items() if k not in touched}
                    after.update({k: self._tree[k] for k in touched if k in self._tree})
                    restored = touched
                elif touched:
                    discard, after = ("protected_path", read_only_message(touched)), self._tree
            row = capture.finish(
                execution["timeout"],
                execution["seconds"],
                execution["limit"],
                after != self._tree,
                self.counter,
            )
            if discard is not None:
                row = discarded(row, *discard)
            elif "scratch" in execution:
                self.scratch = execution["scratch"]
            notes = []
            if restored:
                more = f" and {len(restored) - 8} more" if len(restored) > 8 else ""
                notes.append(
                    "Read-only files were put back as they were: "
                    + ", ".join(restored[:8])
                    + more
                    + "."
                )
            if "carry" in execution:
                self.carry, stats = execution["carry"]
                if stats.get("failed") or stats["skipped"]:
                    notes.append(
                        "Build output from this command could not all be kept for the next "
                        "command (limit 48 MiB and 8192 files)."
                    )
            if notes:
                row = dict(row, content=row["content"] + "\n" + " ".join(notes))
        elif execution["timeout"]:
            return result(
                "timeout", "File operation discarded.", effective_timeout_s=execution["limit"]
            ), self._tree
        elif after != expected:
            raise RuntimeError("unexpected file changes")
        else:
            row["workspace_changed"] = after != self._tree
        return clip(row, self.counter), after
