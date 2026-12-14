"""Versioned function contracts shared by the runtime and model probes."""

import json
import re
from collections.abc import Collection

from .snapshot import MAX_BYTES, path_ok

VERSION = "1.0.0"


def schema(name, description, required, optional=()):
    props = {k: {"type": "string"} for k in required}
    props.update({k: {"type": "integer", "minimum": 0 if k == "offset" else 1} for k in optional})
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": props,
                "required": required,
                "additionalProperties": False,
            },
        },
    }


TOOLS = [
    schema(
        "read_file",
        "Read file or log://ID. Lines start at 1, inclusive. Offset counts characters from 0 in start line.",
        ["path"],
        ["start", "end", "offset"],
    ),
    schema("edit_file", "Replace exactly one literal match.", ["path", "old", "new"]),
    schema("write_file", "Create a new text file only.", ["path", "content"]),
    schema("bash", "Run a shell command in the isolated workspace.", ["command"], ["timeout_s"]),
]
SPECS = {tool["function"]["name"]: tool["function"]["parameters"] for tool in TOOLS}

# Arm B (code mode). The model sees a compact index and two tools. Scripts reach the
# four base tools only through the host bridge, which dispatches them under SPECS.
INDEX = "\n".join(f"- {t['function']['name']}: {t['function']['description']}" for t in TOOLS)
CODE_TOOLS = [
    schema(
        "run_script",
        "Run a Python 3 script in the isolated sandbox. Call tools as "
        "tools.read_file(path=...), tools.edit_file(...), tools.write_file(...), tools.bash(command=...). "
        "Each returns a dict with status and content. Set result to the value you want back.",
        ["script"],
        ["timeout_s"],
    ),
    schema(
        "search_tools",
        "Return full parameter schemas for tools whose name or description matches query.",
        ["query"],
    ),
]
CODE_SPECS = {tool["function"]["name"]: tool["function"]["parameters"] for tool in CODE_TOOLS}


class Reject(ValueError):
    def __init__(self, code, hint):
        self.code = code
        super().__init__(hint)


def unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise Reject("duplicate_key", "Supply each key once.")
    return dict(pairs)


def invalid_number(_):
    raise Reject("invalid_number", "Use finite numbers.")


def decode(raw):
    if not isinstance(raw, str) or len(raw) > MAX_BYTES * 8:
        raise Reject("invalid_json", "Expected a bounded JSON string.")
    try:
        return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid_number)
    except Reject:
        raise
    except (ValueError, RecursionError):
        raise Reject("invalid_json", "Supply one complete JSON object.") from None


WORKSPACE = "/work"


def workspace_relative(path: str) -> str:
    """Read a path the way the shell in the sandbox would: /work is the workspace root.

    Models often send /work/src/a.py or ./src/a.py. Both mean src/a.py. Anything else
    is returned unchanged for the usual checks."""
    if path.startswith("log://"):
        return path
    if path == WORKSPACE or path.startswith(WORKSPACE + "/"):
        path = path[len(WORKSPACE) :].lstrip("/")
    while path.startswith("./"):
        path = path[2:].lstrip("/")
    return path


def nearest(path: str, allowed: Collection[str], limit: int = 8) -> str:
    """Name the approved path the model probably meant, or list the approved paths."""
    base = path.rstrip("/").rsplit("/", 1)[-1]
    close = sorted(p for p in allowed if p.rsplit("/", 1)[-1] == base or p.endswith("/" + path))
    if close:
        return " Did you mean " + " or ".join(close[:limit]) + "?"
    names = sorted(allowed)
    more = f" and {len(names) - limit} more" if len(names) > limit else ""
    return " Approved paths: " + ", ".join(names[:limit]) + more + "." if names else ""


def parse(raw, seen, allowed, *, notes=False, specs=SPECS, scratch=None):
    """Accept one serialized, non-streaming chat choice with its finish reason."""
    choice = decode(raw)
    if not isinstance(choice, dict) or choice.get("finish_reason") != "tool_calls":
        raise Reject("incomplete_call", "Finish a single tool call.")
    if choice.keys() - {"index", "finish_reason", "message", "logprobs"}:
        raise Reject("invalid_envelope", "Unexpected choice fields.")
    if "index" in choice and (type(choice["index"]) is not int or choice["index"] != 0):
        raise Reject("invalid_envelope", "Expected a single choice at index zero.")
    msg = choice.get("message")
    if not isinstance(msg, dict) or msg.get("role") != "assistant":
        raise Reject("invalid_envelope", "Expected an assistant message.")
    if msg.keys() - {"role", "content", "tool_calls"} or not isinstance(
        msg.get("content"), (str, type(None))
    ):
        raise Reject("invalid_envelope", "Unexpected assistant fields.")
    if msg.get("content"):
        try:
            msg["content"].encode()
        except UnicodeError:
            raise Reject("invalid_text", "Invalid assistant text.") from None
    calls = msg.get("tool_calls")
    if not isinstance(calls, list) or len(calls) != 1:
        raise Reject("call_count", "Use exactly one tool.")
    call = calls[0]
    if (
        not isinstance(call, dict)
        or set(call) != {"id", "type", "function"}
        or call["type"] != "function"
        or type(call["id"]) is not str
        or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", call["id"])
    ):
        raise Reject("invalid_envelope", "Expected one named function with a call ID.")
    if call["id"] in seen:
        raise Reject("reused_id", "Use a fresh call ID.")
    fn = call["function"]
    if not isinstance(fn, dict) or set(fn) != {"name", "arguments"}:
        raise Reject("invalid_envelope", "Expected function name and arguments.")
    name = fn["name"]
    if type(name) is not str or name not in specs:
        raise Reject("unknown_tool", "Use a declared tool.")
    spec = specs[name]
    args = decode(fn["arguments"])
    if type(args) is not dict or args.keys() - spec["properties"].keys():
        raise Reject("invalid_fields", "Use only declared fields in one object.")
    for k in spec["required"]:
        if k not in args:
            raise Reject("missing_field", "Supply " + k + ".")
    for k, value in args.items():
        rule = spec["properties"][k]
        expected = int if rule["type"] == "integer" else str
        if type(value) is not expected:
            raise Reject("invalid_type", f"{k} must be a {rule['type']}.")
        if type(value) is int:
            if not rule["minimum"] <= value <= 2**31 - 1:
                raise Reject("invalid_range", "Check " + k + ".")
        elif isinstance(value, str):
            try:
                size = len(value.encode())
            except UnicodeError:
                raise Reject("invalid_text", "Use valid UTF-8.") from None
            if "\x00" in value or size > (65536 if k in ("command", "script") else MAX_BYTES):
                raise Reject("invalid_text", "Remove NULs or shorten " + k + ".")
    if name in ("bash", "run_script", "search_tools"):
        field = {"bash": "command", "run_script": "script", "search_tools": "query"}[name]
        if not args[field].strip():
            raise Reject("empty_command", "Supply " + field + ".")
    else:
        path = args["path"] = workspace_relative(args["path"])
        if notes and path == ".agent_notes.md":
            pass
        elif name == "read_file" and path.startswith("log://"):
            if not re.fullmatch("log://[a-f0-9]{32}", path):
                raise Reject("log_unavailable", "Use a log ID from this run.")
        else:
            try:
                path_ok(path)
            except ValueError:
                raise Reject("unsafe_path", "Use an approved relative path.") from None
            # With scratch files on, write_file may create a path outside the approved set
            # and the file tools may then use it. Reading other unapproved paths stays denied.
            if path not in allowed and (
                scratch is None or (path not in scratch and name != "write_file")
            ):
                raise Reject(
                    "denied", "Path is outside the approved file set." + nearest(path, allowed)
                )
        if args.get("end", 2**31 - 1) < args.get("start", 1):
            raise Reject("invalid_range", "end must be at least start.")
        if name == "edit_file" and not args["old"]:
            raise Reject("empty_match", "Supply a nonempty literal old string.")
    return call["id"], name, args
