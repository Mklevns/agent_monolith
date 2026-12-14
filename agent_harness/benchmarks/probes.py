"""Synthetic conversations only. No tool implementations or execution."""

import json
import time

from ..prompt import CASES as CASES
from ..prompt import request as request
from ..prompt import scripted as scripted
from ..prompt import user as user
from ..schema import unique


def result(msg, i):
    calls = msg.get("tool_calls") or []
    if len(calls) != 1 or msg.get("role") != "assistant":
        raise ValueError("expected one call")
    call = calls[0]
    fn = call["function"]
    args = json.loads(fn["arguments"], object_pairs_hook=unique)
    name, expected = CASES[i]
    if (
        call.get("type") != "function"
        or not isinstance(call.get("id"), str)
        or not call["id"]
        or fn["name"] != name
        or json.dumps(args, sort_keys=True) != json.dumps(expected, sort_keys=True)
    ):
        raise ValueError("unexpected arguments, name or ID")
    return dict(role="tool", tool_call_id=call["id"], content="OK (synthetic result)")


def fixture(i):
    name, args = CASES[i]
    return user(
        f"Call {name} exactly once with these exact JSON arguments: "
        + json.dumps(args)
        + ". After the tool result reply only OK."
    )


def fake_server(body):
    for i in range(len(CASES)):
        if body["messages"][-1] == fixture(i):
            return json.loads(json.dumps(scripted(i)))
    raise ValueError("unknown fixture")


def dry_run():
    rows = []
    for i in range(len(CASES)):
        msg = fake_server(request([fixture(i)]))
        reply = result(msg, i)
        if reply["tool_call_id"] != f"call_{i}":
            raise ValueError("wrong ID")
        rows.append(dict(case=i, call=msg, reply=reply))
    return rows


def measure(server, label, body):
    count = server("count", body)["input_tokens"]
    start = time.monotonic()
    response = server("chat", body)
    choice = response["choices"][0]
    t = response.get("timings", {})
    row = dict(
        label=label,
        preflight=count,
        actual=response["usage"]["prompt_tokens"],
        elapsed_s=time.monotonic() - start,
        response=choice,
        **{
            k: t.get(k)
            for k in (
                "cache_n",
                "prompt_n",
                "prompt_ms",
                "predicted_n",
                "predicted_ms",
                "predicted_per_second",
            )
        },
    )
    server.record(row)
    return row


def protocol(server):
    control = measure(server, "control", dict(messages=[user("")], max_tokens=1))
    empty = measure(server, "empty", request([user("")]))
    ok = []
    for i in range(len(CASES)):
        messages = [fixture(i)]
        for attempt in range(2):
            body = request(messages, 192)
            body["seed"] += attempt
            if attempt:
                body["temperature"] = 0.2
            row = measure(server, f"case-{i}-{attempt}", body)
            msg = row["response"]["message"]
            try:
                reply = result(msg, i)
            except (ValueError, KeyError, TypeError):
                continue
            if row["response"]["finish_reason"] == "length":
                continue
            final = measure(
                server,
                f"reply-{i}",
                dict(request(messages + [msg, reply], 12), tool_choice="none", stop=["\n"]),
            )
            answer = final["response"]["message"]
            if (
                final["response"]["finish_reason"] == "stop"
                and (answer.get("content") or "").strip() == "OK"
                and not answer.get("tool_calls")
            ):
                ok.append(i)
                break
    return dict(
        passed_cases=ok,
        fixed_tokens=empty["actual"] - control["actual"],
        empty_tokens=empty["actual"],
    )


def replay(server, edited):
    history = [user("Project tag A. Reply only OK to each checkpoint.")]
    for i in range(20):
        if edited and i == 10:
            history[0] = user("Project tag B. Reply only OK to each checkpoint.")
        history.append(user(f"Checkpoint {i}."))
        measure(server, f"turn-{i + 1}", request(history))
        # Teacher forcing holds the traffic constant even if the sampled token differs.
        history.append(dict(role="assistant", content="OK"))
