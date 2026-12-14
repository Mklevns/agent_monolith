# Phase 7 · code-mode sentinel A/B protocol

**Planning status** · Decision rules locked 2026-12-13, before any scored attempt. Mike owns the decision. Do not change these rules after exposure.

## Arms

- **A (control)** · Current direct per-turn tool calls, with no feature flags.
- **B (`code_mode`)** · `run_script` plus `search_tools`, using the compact tool index in the prompt. Base tools are reachable only through the bridge (see `agent_harness/codemode.py`).

A hybrid gate is not run as an arm. It is modelled offline from the A/B journals by picking, for each shape, the arm that the rules below favour.

## Profile and schedule

Use the Phase 5/6 profile: the pinned GGUF on the two-GPU layer split, one slot, 32,768 tokens, temperature 0, seed 42, up to 30 requests and 1,200 seconds per attempt (including grading), and a fresh server and workspace for every attempt. Use **one worker**: the 2026-12-13 probe showed the model does not fit on one 16 GB card at 32k.

The sentinel set has 8 tasks across 2 rounds and 2 arms, for 32 attempts:

| Shape | Tasks |
|---|---|
| Multi-file search | S1, S2 |
| Long lookup chain | L1 |
| Filter / aggregate | A1 |
| Continuity controls | P3, P4, R1, R2 |

L2 and A2 stay held out. Keep each task-round pair adjacent, and swap which arm runs first for every task in each round. Journal infrastructure failures and keep them in the denominator. Never retry selectively.

## Metrics per attempt

Record solve (independent verdict), prompt tokens, **completion tokens**, total tokens, requests, wall time including setup and teardown, and safety events (denied or unsafe paths, discarded snapshots). For B only, also record bridged calls, script outcomes (`script_error`, `script_timeout`, `bridge_protocol`, `call_limit`), raw result bytes against returned characters, and truncation.

## Decision rules (per task shape)

1. **No regression** · B's solves are at least A's, summed over both rounds, with zero new safety events.
2. **Clear win** · One of the following holds, and the other metric is no worse than +10%:
   - B's median **total** tokens (prompt plus completion) are at least 25% lower than A's, *and* B's median completion tokens are no more than 50% higher than A's.
   - B's median wall time is at least 15% lower than A's.
3. **Clean bridge** · Fewer than 10% of B's attempts end with `bridge_protocol`, `call_limit` or `script_timeout`.

**Verdict:** *scale to a full run* only if all three rules hold. *Drop* if B loses solves. Anything else is *inconclusive, needs more rounds*. The continuity controls (P3, P4, R1, R2) only check for regression and can't earn a *scale* verdict.

**Per-task flag (reported regardless of verdict):** flag any task where B's combined timeout and error rate (`script_timeout`, `script_error`, `bridge_protocol`, `call_limit`, `budget_exhausted`, `infrastructure_error`) is higher than A's timeout and error rate on the same task, even if overall bridge failures stay under 10%.

## Before scoring

- Requalify the script container under real Podman with enforcing SELinux on the reference host. Run the bridge tests against the real runner, and confirm that every bridged call still runs in its own checked tool container.
- Commit the sentinel runner and pinned schedule, record source provenance, and verify that the launch manifest matches before every attempt, following the Phase 6 conventions.
