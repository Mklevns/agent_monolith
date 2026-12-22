"""Single-agent runtime loop. The model can request a tool, never a verdict."""

import copy
import re
import signal
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from . import interventions as exp
from .codemode import CodeSession
from .common import Clock, Record, Tree, encoded, sha
from .journal import Journal, patch_info, store
from .output import LARGE_TOKENS, Budget, clip, token_counter, wire
from .prompt import CODE_SYSTEM, SEED, SYSTEM, TEMPERATURE, request, scripted, user
from .sandbox import Runner
from .schema import CODE_SPECS, CODE_TOOLS, SPECS, TOOLS, Reject, decode, parse
from .tools import Session
from .verify import grade

EXITS = {
    "verified": 0,
    "failed_checks": 1,
    "unverified": 2,
    "budget_exhausted": 3,
    "stalled": 4,
    "context_limit": 5,
    "unknown_execution_state": 6,
    "infrastructure_error": 7,
    "interrupted": 130,
}
CTX, GENERATE, MARGIN, RESULT = 32768, 2048, 512, 1200
MAX_REQUESTS, SECONDS = 30, 1200


class Stop(Exception):
    def __init__(self, status, reason):
        super().__init__(reason)
        self.status = status


class Deadline(BaseException):
    """Do not let broad exception handlers in tools swallow the wall timer."""


@contextmanager
def wall_timer(seconds: float) -> Iterator[None]:
    def expired(*_):
        raise Deadline()

    old = signal.signal(signal.SIGALRM, expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, max(0.001, seconds))
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


def finish_report(report: Record) -> Record:
    """Add the fields every summary needs. Safe to call on a result written before they existed."""
    generation = report.get("generation_status")
    reason = report.get("generation_reason") or report.get("stop_reason") or ""
    if generation == "final":
        stop_class = "final"
    elif reason == "generation request limit":
        stop_class = "request_limit"
    elif "deadline" in reason:
        stop_class = "deadline"
    elif report.get("status") in ("infrastructure_error", "unknown_execution_state", "interrupted"):
        stop_class = "infrastructure"
    else:
        stop_class = "harness_stop"
    report.setdefault("last_change_request", 0)
    report.setdefault("loop_breaker_used", False)
    report.setdefault("loop_breaker", dict(detected=0, mutations=0, fallbacks=[], stopped=False))
    report.update(
        stop_class=stop_class,
        requests_after_last_change=report.get("requests", 0) - report["last_change_request"],
        # Solved with every request at temperature 0.
        clean=report.get("status") == "verified" and not report["loop_breaker_used"],
    )
    return report


def report_for(out: Path) -> Record:
    return dict(
        run_id=out.name,
        evidence_dir=str(out),
        status="infrastructure_error",
        stop_reason="setup incomplete",
        requests=0,
        preflights=0,
        elapsed_s=0,
        changed_paths=[],
        patch_path=None,
        patch_sha256=None,
        verification=None,
        answer=None,
        tokens=dict(prompt=0, generated=0, cached=0, evaluated=0),
        # Request number of the last accepted tree change (0: none).
        last_change_request=0,
        # True only when a request ran above temperature 0 (loop-breaker fallback).
        loop_breaker_used=False,
        loop_breaker=dict(detected=0, mutations=0, fallbacks=[], stopped=False),
        timing_s=dict(
            count=0.0,
            model=0.0,
            prefill=0.0,
            decode=0.0,
            tools=0.0,
            verification=0.0,
            startup=0.0,
            teardown=0.0,
        ),
    )


def measure_frame(model, generate=GENERATE):
    base = [user("x")]
    input_tokens = model("count", request(base, generate))["input_tokens"]
    lengths = []
    for i in range(5):
        msg = scripted(i)
        follow = base + [msg, dict(role="tool", tool_call_id=f"call_{i}", content="")]
        lengths.append(model("count", request(follow, generate))["input_tokens"] - input_tokens)
    return max(128, max(lengths) + 32)


def rejected_message(journal, response):
    """Hash of the rejected assistant message, kept host-only in the journal's blobs."""
    try:
        return journal.blob(encoded(response["choices"][0]["message"]))
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def classify(response, seen, allowed, notes=False, specs=SPECS, scratch=None):
    choices = response.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or type(choices[0]) is not dict:
        raise Reject("choice_count", "Return exactly one choice.")
    item = choices[0]
    if (
        set(item) - {"index", "finish_reason", "message", "logprobs"}
        or type(item.get("index", 0)) is not int
    ):
        raise Reject("invalid_envelope", "Unexpected choice fields.")
    msg = item.get("message")
    if not isinstance(msg, dict) or msg.get("role") != "assistant":
        raise Reject("invalid_message", "Expected assistant message.")
    text = msg.get("content")
    if isinstance(text, str) and re.search(
        r"<\s*/?\s*(?:tool_call|function|parameter)\b", text, re.I
    ):
        raise Reject("stray_markup", "Use a native call or plain final text.")
    if item.get("finish_reason") == "stop":
        if (
            set(msg) - {"role", "content", "tool_calls"}
            or msg.get("tool_calls") not in (None, [])
            or not isinstance(text, str)
            or not text.strip()
            or "\0" in text
            or item.get("index", 0) != 0
        ):
            raise Reject("invalid_final", "Return a complete plain-text answer.")
        try:
            text.encode()
        except UnicodeError:
            raise Reject("invalid_final", "Use UTF-8.") from None
        return text, None
    raw = wire(item)
    return None, (raw, msg, *parse(raw, seen, allowed, notes=notes, specs=specs, scratch=scratch))


# The temperature fallback is off by default. On the development tasks it turned five
# verified attempts into not-clean ones and added none (eval of 2026-12-14). It stays
# available for testing: config loop_breaker {"max_fallbacks": 2}.
FALLBACK_TEMPERATURE, MAX_FALLBACKS, CALM_AFTER = 0.4, 0, 3


class LoopBreaker:
    """Detect a call that repeats an earlier one with nothing changed, and break the cycle.

    Stage 1 (state mutation, temperature 0): the repeated call is not run again. Its tool
    result is a notice plus the earlier result, so the context changes deterministically.
    Stage 2 (bounded fallback, off unless max_fallbacks is set): if the next repeat comes
    while the breaker is still armed, that reply is discarded and the same request is
    regenerated at FALLBACK_TEMPERATURE with seed base + fallback index.
    Stage 3: a repeat while armed, with no fallback left, ends generation as a safe stop.

    A call counts as a repeat while the tree and scratch files are unchanged. Running a
    different shell command forgets other shell results, because it may have changed
    build output that they depend on.
    """

    def __init__(self, report, settings=None):
        settings = settings or {}
        self.enabled = settings.get("enabled", True)
        self.temperature = settings.get("temperature", FALLBACK_TEMPERATURE)
        self.max_fallbacks = settings.get("max_fallbacks", MAX_FALLBACKS)
        self.stats = report["loop_breaker"]
        self.report = report
        self.seen: dict[tuple[str, bytes], tuple[int, Record]] = {}
        self.armed = False
        self.calm = 0
        self.override: tuple[float, int] | None = None

    def sampling(self) -> tuple[float, int]:
        return self.override or (TEMPERATURE, SEED)

    def changed(self) -> None:
        """The tree or the scratch files changed, so earlier results no longer predict anything."""
        self.seen.clear()
        self.armed = False
        self.calm = 0

    def record(self, name, args, number, row) -> None:
        """Remember a call that actually ran."""
        key = (name, encoded(args))
        if name == "bash":
            for other in [k for k in self.seen if k[0] == "bash" and k != key]:
                del self.seen[other]
        self.seen[key] = (number, row)
        self.calm += 1
        if self.calm >= CALM_AFTER:
            self.armed = False

    def check(self, name, args):
        """Return None for a fresh call, or ("mutate", earlier) / ("fallback", seed) / ("stop",)."""
        if not self.enabled:
            return None
        earlier = self.seen.get((name, encoded(args)))
        if earlier is None:
            return None
        self.stats["detected"] += 1
        self.calm = 0
        if not self.armed:
            self.armed = True
            self.stats["mutations"] += 1
            return ("mutate", earlier)
        index = len(self.stats["fallbacks"]) + 1
        if index > self.max_fallbacks:
            self.stats["stopped"] = True
            return ("stop",)
        self.override = (self.temperature, SEED + index)
        self.report["loop_breaker_used"] = True
        return ("fallback", SEED + index)


def repeat_notice(earlier_request: int, row: Record) -> Record:
    """Stage 1 tool result: say the call was a repeat and show the earlier result again."""
    text = (
        f"Not run again. This is the same call as request {earlier_request} and nothing has "
        "changed since, so the result is the same (repeated below). If the task is complete, "
        "give your final answer now. Otherwise take a different approach.\n"
        f"--- result from request {earlier_request} ---\n" + row.get("content", "")
    )
    return dict(
        status="repeat",
        workspace_changed=False,
        content=text,
        truncated=bool(row.get("truncated")),
        repeat_of=earlier_request,
    )


class Breaker:
    def __init__(self):
        self.failures: Counter[tuple[str, str, object]] = Counter()
        self.malformed = 0
        self.denied = 0
        self.discarded = 0

    def rejected(self, exc):
        # A well-formed call to a path outside the approved set is a scope mistake,
        # not an unparseable reply. Count it separately and show the approved paths.
        if exc.code == "denied":
            self.denied += 1
            if self.denied >= 5:
                raise Stop("stalled", "five denied paths")
            return user(f"Rejected ({exc.code}). {str(exc)[:600]} Use an approved path.")
        self.malformed += 1
        if self.malformed >= 3:
            raise Stop("stalled", "three malformed replies")
        return user(
            f"Rejected ({exc.code}). {str(exc)[:180]} Send one complete tool call or a final answer."
        )

    def observe(self, name, args, row, *, compiler_hint=True):
        target = args.get(
            "path", args.get("command", args.get("script", args.get("query", ""))).strip()
        )
        if name == "bash":
            target = re.sub(r"/tmp/[\w.-]+", "/tmp/*", target)
        key = (name, target)
        if row["status"] == "ok":
            for entry in list(self.failures):
                if entry[:2] == key:
                    del self.failures[entry]
            return None
        code = row.get("error_code", row["status"])
        if name == "bash":
            diagnostic = re.sub(
                r"\b\d+(?:\.\d+)?\s*(?:ms|s|seconds)\b|/tmp/[\w.-]+",
                "*",
                re.sub(r"\bcall[_-][\w.-]+", "*", row["content"][:240]),
            )
            code = (code, row.get("exit_code"), diagnostic)
        self.failures[(*key, code)] += 1
        strikes = self.failures[(*key, code)]
        if strikes >= 3:
            raise Stop("stalled", f"three equivalent {name} failures")
        if strikes == 2:
            if name == "bash" and compiler_hint:
                cue = next(
                    (line for line in row["content"].splitlines() if "error" in line.lower()),
                    row["content"],
                )
                return user(
                    "Inspect the diagnostic and change the command or source before retrying. Tool output: "
                    + " ".join(cue.split())[:240]
                )
            if code == "noop":
                return user(
                    "That edit is already in the file, so sending it again changes nothing. "
                    "Move on: update any other code that depends on the change, such as "
                    "callers in other files, or run the tests."
                )
            return user(
                {
                    "bash": "Inspect the diagnostic and change the failing command or source before retrying.",
                    "edit_file": "Read the current lines and include unique surrounding text.",
                    "write_file": "Check the destination. Edit existing files instead of recreating them.",
                    "read_file": "Check the approved path and line or log cursor.",
                    "run_script": "Inspect the script error or timeout and fix the script before retrying.",
                    "search_tools": "Try a simpler keyword or inspect the declared tool names.",
                }[name]
            )
        return None


def account(report: Record, response: Record, input_tokens: int, generate: int = GENERATE) -> None:
    usage = response.get("usage", {})
    generated = usage.get("completion_tokens")
    if (
        type(usage.get("prompt_tokens")) is not int
        or usage.get("prompt_tokens") != input_tokens
        or type(generated) is not int
        or not 0 <= generated <= generate
    ):
        raise Stop("infrastructure_error", "count mismatch or invalid generation usage")
    report["tokens"]["prompt"] += input_tokens
    report["tokens"]["generated"] += generated
    timings = response.get("timings") or {}
    for bucket, items, scale in (
        ("tokens", {"cached": "cache_n", "evaluated": "prompt_n"}, 1),
        ("timing_s", {"prefill": "prompt_ms", "decode": "predicted_ms"}, 0.001),
    ):
        for dest, src in items.items():
            value = timings.get(src)
            old = report[bucket][dest]
            report[bucket][dest] = None if value is None or old is None else old + scale * value


def loop(model, session, journal, report, task, frame, clock, config=None, on_event=None):
    config = config or {}
    flag = config.get("feature")
    code = flag == "code_mode"

    loops = LoopBreaker(
        report, dict(config.get("loop_breaker") or {}, **({"enabled": False} if code else {}))
    )

    def build(messages, limit):
        temperature, seed = loops.sampling()
        return request(
            messages,
            limit,
            tools=CODE_TOOLS if code else TOOLS,
            system=CODE_SYSTEM if code else SYSTEM,
            temperature=temperature,
            seed=seed,
        )

    messages = [user(exp.prompt(task, config))]
    reminder = exp.Reminder()
    breaker = Breaker()
    timing = report["timing_s"]

    def check_time() -> None:
        if clock() >= session.deadline:
            raise Stop("budget_exhausted", "wall deadline")

    def preflight(body: Record) -> int:
        check_time()
        start = clock()
        report["preflights"] += 1
        try:
            input_tokens = model("count", body)["input_tokens"]
        finally:
            timing["count"] += clock() - start
        check_time()
        if type(input_tokens) is not int or input_tokens <= 0:
            raise Stop("infrastructure_error", "invalid token counter")
        return input_tokens

    limits = config if "production" in config else {}
    ctx = limits.get("context", limits.get("ctx", CTX))
    generate = limits.get("generate", GENERATE)
    max_requests = limits.get("max_requests", MAX_REQUESTS)
    while report["requests"] < max_requests:
        check_time()
        body = build(messages, generate)
        input_tokens = preflight(body)
        if type(frame) is not int or frame < 0:
            raise Stop("infrastructure_error", "invalid token counter")
        limit = ctx - generate - MARGIN - RESULT - frame
        if flag == "context_rebuild" and input_tokens >= 0.7 * ctx and input_tokens > limit:

            def count(history):
                return preflight(build(history, generate))

            messages = exp.rebuild(messages, count, min(limit, ctx // 2))
            body = build(messages, generate)
            before = input_tokens
            input_tokens = count(messages)
            journal.event(
                "rebuild", request=report["requests"] + 1, before=before, after=input_tokens
            )
        if input_tokens > limit:
            raise Stop("context_limit", "insufficient room for the next exchange")
        # Give the next result the large limit while two more of that size would still fit.
        if isinstance(session.counter, Budget):
            session.counter.allow(limit - input_tokens >= 2 * LARGE_TOKENS)
        check_time()
        report["requests"] += 1
        number = report["requests"]
        journal.event(
            "request",
            request=number,
            input_tokens=input_tokens,
            remaining_s=round(session.deadline - clock(), 3),
            temperature=body.get("temperature"),
            seed=body.get("seed"),
        )
        if on_event:
            on_event(f"[req {number}/{max_requests}] generating ({input_tokens:,} tok)")
        response = None
        try:
            start = clock()
            try:
                response = model("chat", body)
                # A fallback applies to one request only.
                loops.override = None
            finally:
                timing["model"] += clock() - start
            check_time()
            if isinstance(response, str):
                response = decode(response)
            if not isinstance(response, dict):
                raise Reject("invalid_json", "Expected one response object.")
            if "error" in response:
                raise Stop("infrastructure_error", "model endpoint error")
            account(report, response, input_tokens, generate)
            if journal.measuring:
                ts = response.get("timings") or {}
                journal.event(
                    "usage",
                    request=number,
                    prompt=input_tokens,
                    generated=response["usage"]["completion_tokens"],
                    evaluated=ts.get("prompt_n"),
                    cached=ts.get("cache_n"),
                    prefill_ms=ts.get("prompt_ms"),
                    decode_ms=ts.get("predicted_ms"),
                    count_us=round(timing["count"] * 1e6),
                    model_us=round(timing["model"] * 1e6),
                )
            answer, call = classify(
                response,
                session.seen,
                session.allowed,
                flag == "workspace_notes",
                CODE_SPECS if code else SPECS,
                getattr(session, "scratch", None),
            )
        except Reject as exc:
            journal.event(
                "rejected",
                request=number,
                code=exc.code,
                message=rejected_message(journal, response),
            )
            messages.append(breaker.rejected(exc))
            continue
        if answer is not None:
            journal.event("final", request=number, answer_sha256=sha(answer.encode()))
            return answer
        raw, msg, key, name, args = call
        check_time()
        verdict = loops.check(name, args)
        if verdict is not None:
            journal.event(
                "loop_detected",
                request=number,
                tool=name,
                arguments=journal.blob(encoded(args)),
                action=verdict[0],
                repeat_of=loops.seen[(name, encoded(args))][0],
                # The reply itself is kept only when it is discarded (fallback or stop).
                **(
                    {}
                    if verdict[0] == "mutate"
                    else dict(message=rejected_message(journal, response))
                ),
            )
        if verdict is not None and verdict[0] == "stop":
            journal.event("loop_stop", request=number)
            raise Stop("stalled", "repetition")
        if verdict is not None and verdict[0] == "fallback":
            # Drop this reply and regenerate the same request above temperature 0. The
            # stage 1 notice is still in the context.
            temperature, seed = loops.sampling()
            report["loop_breaker"]["fallbacks"].append(
                dict(request=number + 1, temperature=temperature, seed=seed)
            )
            journal.event("loop_fallback", request=number + 1, temperature=temperature, seed=seed)
            continue
        journal.intent(key, name, args, number)
        check_time()
        start = clock()
        scratch_before = copy.deepcopy(getattr(session, "scratch", None))
        if verdict is not None:
            # Stage 1: answer the repeated call without running it again.
            earlier_request, earlier_row = verdict[1]
            session.seen.add(key)
            row = clip(repeat_notice(earlier_request, earlier_row), session.counter)
            payload = wire(row, session.special)
            journal.event("loop_mutation", request=number, repeat_of=earlier_request)
        else:
            payload = session.dispatch(raw)
            row = decode(payload)
        timing["tools"] += clock() - start
        if row["status"] == "runner_error":
            journal.event("runner_error", request=number, detail=session.failure)
            raise Stop("infrastructure_error", "runner stopped without confirmed outcome")
        tree = session.tree
        changed = tree != journal.tree
        if changed:
            report["last_change_request"] = number
        if changed or getattr(session, "scratch", None) != scratch_before:
            loops.changed()
        elif verdict is None and row["status"] != "runner_error":
            loops.record(name, args, number, row)
        if flag == "workspace_notes" and args.get("path") == exp.NOTE:
            journal.event("note", request=number, tool=name, status=row["status"])
        if (
            flag == "named_checks"
            and changed
            and name in ("edit_file", "write_file")
            and row["status"] == "ok"
        ):
            row = exp.public_check(
                session.runner,
                tree,
                config["fixture"],
                session.deadline,
                clock,
                number,
                journal,
                row,
                session.counter,
            )
            payload = wire(row, session.special)
        journal.outcome(tree, row, tool_us=round((clock() - start) * 1e6))
        if on_event:
            on_event(
                f"[req {number}/{max_requests}] {name} {args.get('path', '')} -> {row['status']} ({input_tokens:,} tok, {clock() - journal.start:.1f}s)"
            )
        if changed and config.get("stage"):
            journal.event("checkpoint_change", request=number, tree=sha(encoded(tree)))
        messages.extend([msg, dict(role="tool", tool_call_id=key, content=payload)])
        check_time()
        if row.get("error_code") == "discarded_snapshot":
            # The tree is still the last confirmed one. The tool result names the stray
            # files, so let the agent correct the command. Repeats still end the run.
            breaker.discarded += 1
            if breaker.discarded >= 3:
                raise Stop("failed_checks", "shell workspace violated snapshot policy")
        if row.get("error_code") == "budget_exhausted":
            raise Stop("budget_exhausted", "tool deadline")
        # A repeat was not run, so it is neither a new failure nor a success.
        hint = (
            None
            if verdict is not None
            else breaker.observe(name, args, row, compiler_hint="production" in config)
        )
        if flag == "finish_hint" and number < max_requests and reminder.observe(changed):
            journal.event("finish_hint", request=number)
            messages.append(
                user(
                    "If the task is resolved, give your final answer now. Otherwise address the remaining concrete failure."
                )
            )
        if hint:
            journal.event("hint", request=number, tool=name)
            messages.append(hint)
    raise Stop("budget_exhausted", "generation request limit")


def attempt(
    out: Path,
    runner: Runner,
    model,
    initial: Tree,
    task: str,
    config: Record,
    *,
    clock: Clock = time.monotonic,
    frame: int | None = None,
    on_event=None,
    session_factory=Session,
    verifier=grade,
    deadline: float | None = None,
) -> Record:
    start = clock()
    limits = config if "production" in config else {}
    deadline = start + limits.get("seconds", SECONDS) if deadline is None else deadline
    report = report_for(out)
    journal = Journal(out, initial, task, config, clock)
    metrics = getattr(runner, "metrics", [])
    first = len(metrics)
    if config.get("feature") == "workspace_notes":
        session_factory = exp.NotesSession
    if config.get("feature") == "code_mode":
        session_factory = CodeSession
    # With the loaded model's markup tokens, results escape only those strings.
    special = getattr(model, "special_tokens", None)
    code_mode = config.get("feature") == "code_mode"
    session = session_factory(
        runner,
        initial,
        config["allowed"],
        deadline=deadline,
        clock=clock,
        counter=Budget(token_counter(model)),
        **(dict(special=special) if special else {}),
        # Scratch files let the agent write its own test or probe files without
        # touching the patch. Code mode keeps the strict file set.
        **(dict(scratch=True) if config.get("scratch", True) and not code_mode else {}),
        editable=config["editable"],
        sandbox_file_ops=config.get("production", {}).get("sandbox_file_ops", True),
    )
    if config.get("feature") == "code_mode":
        session.journal = journal
    try:
        with wall_timer(deadline - clock()):
            if clock() >= deadline:
                raise Deadline()
            if frame is None:
                started = clock()
                frame = measure_frame(model, limits.get("generate", GENERATE))
                report["timing_s"]["count"] += clock() - started
            report["framing_reserve"] = frame
            try:
                report["answer"] = loop(
                    model, session, journal, report, task, frame, clock, config, on_event
                )
            except Stop as stop:
                session.close()
                report.update(generation_status=stop.status, generation_reason=str(stop))
                exp.finalize_stop(
                    stop, out, runner, journal, report, config, initial, deadline, clock, verifier
                )
            else:
                session.close()
                report["generation_status"] = "final"
                report.update(patch_info(out, initial, journal.tree, config["allowed"]))
                started = clock()
                verdict = verifier(runner, initial, journal.tree, report, config, deadline, clock)
                report["timing_s"]["verification"] = clock() - started
                report.update(
                    verification=verdict, status=verdict["status"], stop_reason=verdict["reason"]
                )
            if clock() >= deadline:
                raise Deadline()
    except Stop as exc:
        report.update(status=exc.status, stop_reason=str(exc))
    except Deadline:
        if hasattr(model, "cancel"):
            model.cancel()
        report.update(status="budget_exhausted", stop_reason="wall deadline")
    except KeyboardInterrupt:
        if hasattr(model, "cancel"):
            model.cancel()
        report.update(status="interrupted", stop_reason="operator interrupt")
    except Exception as exc:
        report.update(
            status="infrastructure_error", stop_reason=f"{type(exc).__name__}: {str(exc)[:300]}"
        )
    finally:
        session.close()
    if journal.pending:
        report.update(
            status="unknown_execution_state", stop_reason="unconfirmed call " + journal.pending
        )
    if not report["patch_path"]:
        report.update(patch_info(out, initial, journal.tree, config["allowed"]))
    for stage in ("startup", "teardown"):
        report["timing_s"][stage] = sum(metric.get(stage + "_s", 0) for metric in metrics[first:])
    report["elapsed_s"] = clock() - start
    if config.get("stage"):
        journal.event(
            "termination",
            generation=report.get("generation_status", report["status"]),
            reason=report.get("generation_reason", report["stop_reason"]),
            remaining=deadline - clock(),
            skip=report.get("skip"),
            verification_s=report["timing_s"]["verification"],
        )
    journal.event(
        "terminal",
        status=report["status"],
        patch_sha256=report["patch_sha256"],
        requests=report["requests"],
        tokens=report["tokens"],
        preflights=report["preflights"],
        timing_s=report["timing_s"],
    )
    store(out / "result.json", finish_report(report))
    return report
