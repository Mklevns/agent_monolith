# Phase 3 · Autonomous coding agent

**Implemented. Fedora acceptance remains open.** On December 13, 2026, all 82 automated tests passed, including 17 Phase 3 tests. The live runner stopped at Podman setup before any scored attempts. This execution environment exposes the Podman runtime directory as read-only and lacks GPU access. Run the following from the trusted project root on the Fedora workstation as the ordinary desktop user.

## Run the six trials

Stop any existing llama-server first. The driver starts its own model process. The current project already has a rebuilt driver. When starting from the source archive, put the original GGUF in the project root and run `bash build.sh` once with the Phase 0 llama.cpp build available.

```bash
python3 -m agent_harness phase3
```

The command prints the evidence directory first. Add `--json` for a single JSON report on standard output with progress on standard error. Use `python3 -m agent_harness phase3 --self-test` for scripted checks alone. That mode needs Python, Git and the local Phase 1 test toolchain. It returns `pass` and exit 0 when the scripted gates pass and never awards a live verdict.

| Gate | Local result | Evidence |
| --- | --- | --- |
| M3-01 | Pass | Malformed, parallel, duplicate, reused and truncated calls rejected. Fault injection preserved the last confirmed edit after an uncertain write. |
| M3-02 | Pass | Second-strike hint, third-strike stop, progress reset, separate malformed cap, fake deadline and 30-request ceiling. |
| M3-03 | Pass | Exact context boundary and overflow, count mismatch, false claim, patch tampering, successful scripted Python and Rust grading, and JSON exit codes. |
| M3-04 | Blocked, 0 of 6 attempted | Podman setup failed before fixture controls. No live score is available. |

See `evidence/M3/1797152024976530646/{tests.log,summary.json}` for the automated run. A separate CPU diagnostic used the actual GGUF, the rebuilt driver and a simulated filesystem with shell execution disabled. Python produced a pagination patch in 7 requests. Rust added an empty-slice guard in 6. Both are **unverified**. See `evidence/M3/cpu-1797151846936263391/diagnostic.json` for that development revision and timings. Neither diagnostic contributes to M3-04.

## What the live command checks

1. Run the regression suite. Lock the Phase 1 runner, check the Phase 2 schema and offline rootfs digest, verify the rootless Podman environment, check both GPUs and hash the GGUF. The validated image is specific to the workstation. A different toolchain or rootfs requires revalidation.
2. Confirm each broken fixture fails for the expected reason and each reference patch passes in isolation. Freeze source and driver hashes, model and template identities, commits, image, tasks, order, flags and budgets in `baseline.json`.
3. Run P1, R1, P1, R1, P1, R1. Every attempt starts with a new model process, clean tree and empty journal. The driver calls the pinned llama.cpp server handlers over local pipes. This replaces the draft's shared HTTP endpoint so that each run begins with a fresh slot. The fixed profile uses build b13237-e985837fb, Q5_K_M, 32,768 tokens, one slot, equal layer split, temperature 0 and seed 42. GPU output can still vary.
4. Apply the exported patch to a second clean tree. Match content and modes, add the trusted grader, then run it in a fresh offline container. Require a nonempty patch, exit 0, expected output and unchanged graded files. P1 checks first, middle, partial and out-of-range pages. R1 checks empty and nonempty slices.
5. Require six recorded attempts, at least one verified patch in each language and no infrastructure failures. An interrupt, uncertain execution or unconfirmed cleanup halts the suite. Preserve failed attempts. After changes run a new full suite. Keep the baseline untagged until all four gates pass.

## Run one task

Use a separate, clean, ordinary Git checkout with a full SHA-1 HEAD commit. This example assumes the named files exist and the check uses only the available offline toolchain.

```bash
repo=/path/to/checkout
python3 -m agent_harness run --repo "$repo" \
  --commit "$(git -C "$repo" rev-parse HEAD)" \
  --file page.py --read-only test_page.py \
  --task 'Fix zero-based pagination in page.py. Preserve the API.' \
  --check 'python3 -B -m unittest test_page' --json
```

Repeat `--file` for editable inputs, `--read-only` for protected inputs and `--create` for approved new destinations. Name relevant files in the task. Only approved inputs are copied. Direct protected edits are rejected and changes to protected content from shell commands are discarded at the snapshot boundary. The original checkout is never mounted or patched. Review the exported diff before applying it. Choose a meaningful check and protect its test files. A repository verdict is only as strong as the operator's command. Omitting it yields `unverified` on normal completion.

## Limits and recovery

Each attempt has 20 minutes including loading, inference and grading. Cleanup can continue beyond the deadline. The loop allows 30 generation requests, 2,048 generated tokens per response, a 512-token safety margin and 1,200 tokens for a tool result. Measure additional message framing and subtract it from the 29,008-token input ceiling. The rendered count includes the fixed prompt and four schemas. The loop stops before overflow. No compaction, notes, hooks or sampling changes are enabled.

A durable intent precedes dispatch. After teardown, the runner publishes a content-addressed checkpoint and syncs its outcome before adding the tool reply. An uncertain operation stops execution. To inspect a trusted attempt directory, use its actual path in place of the example.

```bash
python3 -m agent_harness recover evidence/M3/SUITE_ID/P1-1 --json
```

For an individual repository run use the `attempt` subdirectory. Recovery checks the journal chain and checkpoint hashes, lists orphan checkpoints and exports confirmed changes as `recovered.patch`. It never resumes generation or repeats a command. A pending intent or torn record yields an unknown state. Hashes detect corruption and provide no authentication against someone who can rewrite the evidence directory.

Keep evidence private. Manifests, source snapshots, answers, patches and bounded check diagnostics may contain sensitive data. Raw shell log pages expire when the session closes. The suite writes `controls.json`, `baseline.json`, incremental `progress.json` and `summary.json`. Per-attempt `result.json` includes timing, tokens, patch identity and verification. Container startup and teardown times overlap tool or verification time.

| Exit | Terminal status | Meaning |
| ---: | --- | --- |
| 0 | verified | Independent check or full suite passed |
| 1 | failed_checks | Candidate or suite missed acceptance |
| 2 | unverified | No independent check configured |
| 3 | budget_exhausted | Request or time limit |
| 4 | stalled | Retry breaker |
| 5 | context_limit | Insufficient space for the next exchange |
| 6 | unknown_execution_state | Missing confirmation or torn record |
| 7 | infrastructure_error | Setup, model, journal or isolation failure |
| 130 | interrupted | Operator interruption at a confirmed boundary |
