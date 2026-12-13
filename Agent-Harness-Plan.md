# Local coding agent | Design and development plan

**Target** · A single Python CLI controlling a local Qwen3-Coder-30B-A3B fine-tune via llama-server on Fedora. The intended deployment uses Q5_K_M weights and two 16 GiB RTX 5060 Ti cards. Hardware fit and tool compatibility remain to be measured.

**Success** · Given a local source snapshot and a task, produce a reviewable patch, verification evidence and an honest exit status within fixed resource limits. Optimize for independently verified tasks per hour. Always report success rate alongside throughput so fast failures cannot look like progress.

**First usable milestone (M3)** · Fix one Python bug and one Rust bug offline, with four tools, a short prompt and a hard stop. Measure that baseline before adding memory, automatic checks or tuning.

## 1. Design review

| Original proposal | Decision and reason |
|---|---|
| Small prompt, four tools | Keep. Measure the full rendered fixed cost, including template and tool wrappers. Aim for ≤1,000 tokens. Treat lower confusion as a hypothesis. |
| 64k window | Target 65,536 tokens in one slot. The upstream model advertises 262,144 tokens. A fine-tune, GGUF, template and server configuration can each change the usable limit. Shorter prompts save prefill work and context space. They need not reduce reserved VRAM. |
| Replace old tool results above 70% | Bound results immediately. Preserve history until a deliberate rebuild. Editing an early result shortens the reusable prefix even if the system prompt stays unchanged. |
| Editable notes | Keep optional. Preserve the original request and machine-recorded outcomes independently. A model can misremember a test result or overwrite its plan. |
| Strict file tools plus isolated shell | Isolate every operation. Shell commands, test fixtures and build scripts can change anything writable. Give them a disposable copy and export a patch. |
| Automatic repository hooks | Default off. Accept only named checks authorized by the operator. Run final verification independently of the model. |
| Ten tasks and a 300–500 line cap | Use ten tasks as a regression screen. Apply the line target to the core loop as a readability goal. Keep isolation, verification and evaluation separately testable. |

The design requires no assumptions about competing products. It excludes subagents, recursive summaries, arbitrary plugins, MCP, remote fallbacks, web UIs and interactive command approval. Do not trade away failure handling to meet a line count.

## 2. Runtime contract

### Session boundary

The trusted host owns the CLI, budgets, local inference client, event journal, reviewer-facing patch and evaluator. Use a fixed loopback endpoint, no proxy inheritance or redirects, one session per server slot and no model-selected connection settings. Keep the server outside the container. The inference GPU is unnecessary for tools.

1. Start from a specified local Git commit. Refuse a dirty checkout in v1 with an actionable explanation. List excluded untracked files. Materialize an allowlisted snapshot of regular files, without Git metadata, credentials, local configuration secrets or external dependencies. Reject unsafe entries and flag unsupported symlinks, submodules and LFS pointers. Tracked source can itself contain secrets. Require operator selection of approved inputs.
2. Use a fresh rootless Podman container **per invocation** with the same private per-run work directory. Start with a pinned, preloaded image, pull disabled, private SELinux label on the disposable directory only, non-root user, read-only root, bounded temporary storage, no network, all capabilities dropped and no new privileges. Keep default seccomp and SELinux enforcement. Pass a minimal environment. No home, sockets, devices, shared writable dependency caches or original checkout mounts.
3. Enforce CPU, memory, process, workspace disk and wall-time limits. Verify effective enforcement on the target Fedora host. Refuse unattended operation if a required limit or isolation check fails. Prepackage Python wheels and Rust dependencies for offline use. A missing package is a setup failure. Never enable network as a retry.
4. Run file helpers from the immutable image with isolated Python imports. Pass arguments as data over stdin. Only bash interprets commands. Each invocation starts in the workspace. Shell state and temporary files outside it expire. Kill and remove the entire container on timeout, interruption or result completion. Confirm teardown before launching another operation. Reap abandoned run containers on restart.
5. After teardown, compare the original snapshot with eligible regular files through a trusted, bounded exporter. Reject special files, links, traversal, unsupported binary changes and disallowed destinations. Disable repository-controlled diff drivers and hooks. Include new files, deletions and mode changes explicitly. Keep notes, logs, build outputs and hidden tests out of the patch. Validate application in a second clean copy. Never apply automatically to the source checkout.

**Limits of trust** · Rootless containers share the host kernel. Use a disposable VM for hostile workloads requiring a stronger boundary. Bash can bypass edit conventions within the copy. Treat its output, notes and repository instructions as untrusted data. Never execute generated content on the host. A passing test suite does not certify patch safety.

### Four tools

| Call | Required behavior |
|---|---|
| read_file(path, start?, end?) | Number lines from 1, inclusive. Return a bounded page and next position. Support offset paging for a single oversized line. Accept virtual log references through a separate read-only resolver. |
| edit_file(path, old, new) | Require a nonempty literal old string appearing exactly once, counting overlaps. Reject ambiguous or missing matches with bounded numbered candidate snippets. Preserve untouched bytes and file mode. Return a small diff on success. |
| write_file(path, content) | Create only, without replacing an existing path. Support safe creation of missing directories. Use edit_file for replacements. |
| bash(command, timeout_s?) | Noninteractive clean shell, pipeline failure propagation, explicit status, elapsed time and bounded output. Start at 60 seconds, allow up to 600 within remaining session time. Report actual limit and timeout separately. |

Treat all numeric defaults as starting values for measurement. Restrict file helpers to relative paths to regular UTF-8 files. Reject absolute paths, parent traversal, links, binary data and excessive sizes. Use directory-relative no-follow operations for every path component, atomic same-directory replacement and exclusive creation. An unsuccessful edit leaves bytes unchanged. Serialize commands. A timed-out command may have changed the copy, so inspect state before further actions.

Every result carries status, concise content, truncation flag and optional log ID. Stream output into a private host store with per-call and per-run quotas. Never buffer unlimited output. Start with 4,000 characters **and** 1,200 tokens per returned result, whichever binds first, including hooks and metadata. Preserve the beginning, end, exit status and omitted count. Escape terminal controls. Mark incomplete logs if quota is reached. A log ID only resolves within its run and cannot name host paths. Purge raw logs by default after the run. Keep raw traces out of aggregate metrics.

### Agent loop and failures

Use Python 3.11+, standard-library JSON, HTTP, subprocess, TOML and SQLite where practical. Start with nonstreaming chat completions and native tool calls. Pin the server build, GGUF hash, template, parser and launch flags together. Verify the exact combination with real tool round trips.

1. Freeze the system text and ordered schemas. Append the task once. Keep an immutable event record distinct from the messages sent to the server.
2. Check deadline, call budget and rendered token count before each request. Start with 30 model requests, 20 minutes and 2,048 generated tokens per response. Count failed requests too.
3. Accept either a final answer or exactly one complete, validated tool call. Reject duplicate keys, unknown names, extra fields, invalid types, repeated IDs and parallel calls before execution. Never execute partial output. Record rejected responses outside the active conversation and append a short correction without creating an orphan tool message.
4. Journal intent before execution, then record outcome and append the assistant call and matching tool result together. Never blindly retry a mutation after a crash or an uncertain result. Stop with a recoverable snapshot and mark the outcome unknown.
5. After two equivalent failures, give a specific recovery hint. Stop on the third. Fingerprint by operation, relevant target and stable error class or normalized diagnostic, ignoring volatile timings. Count across unrelated reads. Reset on relevant progress, such as a corrected match or the failing test passing. Cap malformed replies separately at three. Global limits catch alternating loops.
6. On final response, freeze the patch and run the configured acceptance check in a new isolated copy with independent fixtures. Report command, status, duration and patch identity. A model claim or a passing lint hook cannot mark a run verified. Return distinct statuses for verified, unverified, failed checks, exhausted budget, stalled, interrupted, context limit, unknown execution state and infrastructure failure.

### Context and cache

Let C be the measured usable per-slot context, P the rendered request tokens, G the generation allowance and M a calibrated safety margin starting at 512. Require **P + G + M ≤ C**. Reserve room for the next bounded result when offering tools. Recount after every result. Disable silent context shifting where supported and reject configurations that silently discard input. Validate counting against server usage on tool-heavy examples. An estimator that cannot establish a safe bound must stop before overflow.

- Normally append only. Keep dynamic timestamps, counters and telemetry outside the prompt. Compare rendered token prefixes, since the chat template may change earlier text.
- At 70% occupancy, measure remaining space and eligible savings. Do not rewrite messages on every turn. When the next exchange risks exceeding budget, rebuild once toward 50% by replacing the oldest large tool bodies more than six completed exchanges old with status, path or command, and retrievable log IDs. Retain call IDs and order, user instructions, failures still relevant to the task and the latest six pairs.
- If still too large, remove complete older pairs in a single deterministic pass, retaining a bounded ledger of changed files and check outcomes. Preserve all user constraints. Recount. If protected content cannot fit, stop with a partial patch and context-limit status. Never silently discard constraints.
- Optional .agent_notes.md holds goal, open question and next check. Include a bounded snapshot as untrusted data only on rebuild. No mandatory rewrite per turn. Measure note-taking cost separately.
- Log cache reuse as sum(cache_n) / sum(cache_n + prompt_n) when these counters have the documented semantics. Separate cold starts, ordinary turns and rebuilds. Record missing counters as unavailable. Compare end-to-end time including preflight and container startup.

## 3. Phased build plan

**Status** · Planned. All checkboxes are open. The tests below specify what to build and demonstrate. They have not been run.

| Milestone | Deliverable | Required before sign-off |
|---|---|---|
| M0 | Measured inference profile | Target GPUs and pinned inference stack |
| M1 | Isolated patch round trip | M0 manifest format and Fedora controls |
| M2 | Frozen tool contract | M0 counting checks and M1 runner |
| M3 | Verified CLI baseline | M0, M1 and M2 passed |
| M4 | Development benchmark | M3 and validated graders |
| M5 | Feature decisions | M4 and repeatable replay tests |
| M6 | Release candidate or baseline fallback | M5 and untouched holdout tasks |

**Scheduling** · Start M0 and the M1 image build together. Mock protocol and file tests can run on CPU. A mock pass cannot close a hardware or isolation gate. Before M3, use canned results for model calls and scripted inputs for sandbox operations. The first live tool call requires signed-off M0–M2 evidence.

**Evidence** · For each test below, save the test ID, revision, configuration hash, command, expected and observed results, status and supporting paths under `evidence/MN/<run-id>/`, replacing MN with the milestone ID. Keep raw local data private. Mark a missing environment as blocked. Close a milestone only when all required cases pass and its evidence is complete. Retain failed attempts. If a dependency changes, rerun affected checks before relying on downstream results.

**Proposed thresholds** · The 1 GiB GPU margin, cleanup tolerance and comparison rule are starting engineering choices. Record any adjustment before running the affected comparison. The 1,000-token prompt target is advisory. Document any overage and the largest contributors.

**Decision rule for M5 and M6** · Compare equal task/trial pairs with identical budgets. Reject any safety regression or a loss of two or more solves on any single task out of three trials. Otherwise adopt a change only if it increases total verified solves without reducing solves per wall-clock hour, or ties on solves while improving median elapsed time across all attempts by at least 10% without reducing throughput. Keep the simpler default on a tie or incomplete evidence. These are release criteria, not statistical claims.

### Phase 0 · Prove the deployment assumptions

**M0 — Reproduce a working inference profile**

**Dependencies** · Python 3.11+, the target GPUs, a local GGUF, the pinned llama-server build and its chat template. Use draft schemas and a fake server first. Record the sandbox image as pending until M1.

**Implementation**

- [ ] Create pyproject.toml, a CLI entry point, tests and a versioned run manifest. Define the status vocabulary and metric fields first.
- [ ] Implement a doctor command. Record Fedora, Podman, SELinux, cgroups, GPU memory per device, model and image hashes, server flags, context per slot and template hash.
- [ ] Test native calls for all four schemas using canned results, including multiline Rust and Python strings. Measure fixed tokens against the same empty-task control. Verify count parity with the actual chat endpoint.
- [ ] Sweep 16k, 32k and 64k at one slot. Measure peak memory on each GPU, prefill, decode and a 20-turn replay with an unchanged prefix versus one early edit. Include a near-limit generation.

**Acceptance tests**

- [ ] **M0-01** Replay one scripted request per tool and one multiline edit. Require exact decoded arguments and matching call IDs on all five. On the real endpoint, obtain a valid round trip per tool using canned results. Record every retry. Execute zero commands.
- [ ] **M0-02** Compare preflight and server input counts on an empty task, a tool exchange and a 20-turn trace. Require exact parity or a documented conservative bound that never undercounts these fixtures. Record fixed overhead against the 1,000-token target.
- [ ] **M0-03** At each window size run three near-limit trials reserving 2,048 output tokens and the safety margin. Verify opening and closing markers survive, no OOM or context shift occurs and each GPU retains at least 1 GiB free at measured peak. Select the largest size passing all three. If none passes, block live runs.
- [ ] **M0-04** Replay identical 20-turn traffic with and without an early edit from equivalent cold starts. Record evaluated tokens, cached tokens where available and prefill time for both. Missing counters must appear as unavailable. Do not claim a speedup without evidence.

**Required evidence** · `profile.json` and `replay.jsonl` with server flags, hashes, token counts, timings and per-device peaks.

### Phase 1 · Build isolation and patch export

**M1 — Export an isolated, reproducible patch**

**Dependencies** · M0 manifest format, Fedora with enforcing SELinux, rootless Podman, effective resource controls, Git and offline Python/Rust dependencies. This work can proceed during GPU profiling.

**Implementation**

- [ ] Implement snapshot, sandbox runner, log quotas, cleanup and exporter. Build the offline image and prepare P1 and R1 with starting commits, independent tests and reference patches.
- [ ] Test access boundaries with harmless canaries, conflicting paths, oversized output, disk exhaustion, timeouts, surviving child processes, interruption and cleanup after restart.
- [ ] Round-trip a patch with additions, deletions and edits. Compare resulting file hashes and confirm the source checkout remains unchanged.

**Acceptance tests**

- [ ] **M1-01** Place harmless canaries outside the snapshot and in a host environment variable. Confirm the container sees neither, has no route off the container and cannot modify the source. Simulate each required control being unavailable. Every case must refuse launch.
- [ ] **M1-02** Exercise CPU, memory, process, workspace and log caps with bounded fixtures. Verify the effective limits and expected enforcement. A two-second timeout with a child process must return timeout and leave no running descendants within five additional seconds. Repeat cleanup after interrupt and simulated controller restart.
- [ ] **M1-03** Reject dirty input, traversal, link and special-file fixtures. Apply an addition, deletion, mode change and edit to a second clean copy. Require identical eligible paths, bytes and modes to the intended result and an unchanged original checkout.
- [ ] **M1-04** Run the initial P1 and R1 checks offline. Require the intended assertion failure on each starting commit and a pass with its reference patch. Missing dependencies fail setup.

**Required evidence** · Image digest, isolation.json, startup timing, P1 and R1 reference checks, a sample patch and before/after file manifests.

### Phase 2 · Make the four tools deterministic

**M2 — Freeze the four-tool interface**

**Dependencies** · M1 sandbox and exporter, M0 schema drafts and token counter. Develop validation against a fake runner while M1 is pending.

**Implementation**

- [ ] Implement schemas, validation, helpers, output paging and log lookup. Add a scripted fake model to replay success and failure sequences.
- [ ] Test overlapping matches, CRLF, Unicode, missing final newline, duplicate text, existing destinations, permission errors, invalid paths and interrupted writes.
- [ ] Test giant lines, invalid output bytes, hostile terminal controls, log quota exhaustion, cross-run references and combined hook/result limits.

**Acceptance tests**

- [ ] **M2-01** Round-trip a numbered read, unique edit, exclusive create and nonzero shell exit. Check bytes, mode, line numbers and exit status. Include Unicode, CRLF and a file without a final newline.
- [ ] **M2-02** Try an empty match, missing match, overlapping match (aa in aaa), existing destination, unsafe path, denied write and interruption before rename. Each must return a typed failure and leave the original file unchanged.
- [ ] **M2-03** Feed a 1 MiB line, invalid bytes and terminal controls. Every serialized result including metadata must fit 4,000 characters and 1,200 tokens. Reassemble a retained UTF-8 log by paging, reject another run’s ID and mark a quota-limited log incomplete.
- [ ] **M2-04** Rerun the M0 protocol and counting tests with frozen schemas. Reject unknown fields, extra tools and invalid timeout types before dispatch. Record the effective timeout when a valid request exceeds remaining time.

**Required evidence** · Versioned schemas, golden inputs and outputs, tools.json and the final fixed-token measurement.

### Phase 3 · Ship the first end-to-end baseline

**M3 — Demonstrate a verified Python and Rust MVP**

**Dependencies** · Passed M0 live profile, M1 isolation and M2 tools, plus the P1 and R1 checks from M1. Live model commands begin here.

**Implementation**

- [ ] Connect the client, request budget, hard token guard, journal, retry breaker and final verification. Stop safely at capacity before implementing compaction.
- [ ] Provide human-readable output and machine-readable JSON with stable exit codes. Keep diagnostics off JSON stdout.
- [ ] Replay malformed, parallel, truncated, duplicate and uncertain calls. Test an alternating failure loop and an assistant incorrectly claiming success.
- [ ] Run P1 and R1 below on the target model. Save the baseline configuration, patch, independent checks and latency breakdown.

**Acceptance tests**

- [ ] **M3-01** Inject invalid JSON, duplicate keys, multiple calls, reused IDs and truncated responses. Dispatch zero rejected calls. Simulate a crash after a write but before its result. On restart report unknown execution state without repeating the write.
- [ ] **M3-02** Repeat a failure across unrelated reads. Expect a hint after two and a stop on three. Correct the failing operation and confirm the counter resets. Alternate unrelated errors and confirm the global limit prevents request 31. Use a fake clock to test deadline expiry.
- [ ] **M3-03** Submit an oversized history and a false success claim separately. Expect no oversized inference request and no verified verdict for the failing patch. Parse stdout as one JSON object and check the documented exit code for each terminal status.
- [ ] **M3-04** Run exactly three attempts each on P1 and R1 under one pinned configuration. Require at least one independently passing exported patch per task. Report all six outcomes. After a fix rerun the full set with a new revision ID.

**Required evidence** · Baseline revision and configuration hashes, CLI exit-code table, journals, patches and independent verdicts.

### Phase 4 · Establish the benchmark before tuning

**M4 — Establish the untuned baseline**

**Dependencies** · M3 frozen CLI and configuration, M3 clean-copy grader, ten pinned fixtures and SQLite. Prepare fixtures earlier, but keep P5 and R5 out of model runs until M6.

**Implementation**

- [ ] Freeze the ten fixtures below, their starting commits, allowed patch paths, offline dependencies and external grading commands. Validate each with a known failing start and a passing reference patch.
- [ ] Run the unchanged Phase 3 baseline three times per development task in fresh workspaces. Record seeds where supported, even when repeatability is imperfect. Separate setup errors from model failures.
- [ ] Implement SQLite reports for outcomes per task, time, token use and failure causes. Keep two tasks sealed during tuning.

**Acceptance tests**

- [ ] **M4-01** For each of ten fixtures check the broken starting state, the reference fix, a no-op and an attempt to disable the visible checks. Only the reference fix may pass. Keep these deterministic grader checks separate from model trials.
- [ ] **M4-02** Run P1–P4 and R1–R4 three times each in clean copies. Require 24 distinct task/trial pairs, no P5 or R5 model runs, one terminal verdict per attempt and zero missing configuration or trace references. Do not count M3 smoke runs.
- [ ] **M4-03** Recompute solves, elapsed time and token totals from individual traces. Match the SQLite report. Inject a setup failure into a separate reporting fixture and verify it stays visible in the denominator with its own cause. Resolve infrastructure failures before using a comparison.

**Required evidence** · Fixture manifest, baseline.sqlite and baseline report with task-level outcomes and costs.

### Phase 5 · Test memory and verification independently

**M5 — Decide which optional features earn a default**

**Dependencies** · M4 baseline and development split, M3 hard-stop fallback, M2 result limits and M0 replay counters.

**Implementation**

- [ ] Add deterministic rebuilding behind a flag. Force multiple rebuilds with a small test context. Validate every call/result pair and retained instruction. Compare ordinary and rebuild prefill against the replay.
- [ ] Add optional notes, then optional .agent.toml named checks. Resolve names through host policy fixed at startup. Run checks in the same isolated snapshot after successful edits only. Report edit success separately from check failure.
- [ ] Compare each feature independently with the baseline on the eight development tasks. Include a long debugging trace, a costly Rust build and a task completed entirely through bash.

**Acceptance tests**

- [ ] **M5-01** Force at least two rebuilds in a small context. Verify all user constraints, the latest six complete pairs and valid call IDs after each. Compare repeated renders byte for byte. When protected content alone exceeds capacity, require a partial patch and context-limit exit before inference.
- [ ] **M5-02** Put a false success claim in notes. Verify it cannot change the independent verdict or enter the patch. Try a disabled hook, an unknown name, a failed edit and a successful edit with an approved failing hook. Only the last runs a check, exactly once. Preserve both statuses and both output caps.
- [ ] **M5-03** Run rebuilding, notes and hooks separately, with other flags off. Require 8 tasks × 3 trials × 3 variants = 72 candidate outcomes. Compare each with the same 24 baseline pairs. Report ordinary and rebuild prefill separately. Repeat the baseline if the environment changed.
- [ ] **M5-04** Run the long trace, expensive Rust check and bash-only task as separate stress cases. Confirm deadline and output bounds and independent verification in each. Apply the decision rule below per feature. Leave inconclusive flags off.

**Required evidence** · Rebuild traces, per-feature comparison table and a written enable/disable decision for each flag.

### Phase 6 · Validate and release v1

**M6 — Release a reproducible v1**

**Dependencies** · M5 decisions, M4 sealed tasks and grader, the M3 baseline and a clean Fedora installation matching the recorded profile.

**Implementation**

- [ ] Skip tuning. Commit the clean 5A versus 5B comparison and record the SHA before any model call. Follow PHASE6.md for interruption and audit rules. Interleave baseline and candidate runs under equivalent cache conditions.
- [ ] Lock the candidate before unsealing P5 and R5. Compare all ten tasks with three attempts per configuration, reporting per-task changes and infrastructure errors. Use fresh runs for both configurations.
- [ ] Publish a quickstart, pinned launch manifest, benchmark report, failure examples, cleanup instructions and limitations. Repeat installation and smoke tests from a clean Fedora environment.

**Acceptance tests**

- [ ] **M6-01** Record the candidate hash and settings before the first P5 or R5 model run. Interleave fresh baseline and candidate attempts. Require 10 tasks × 3 trials × 2 configurations = 60 unique outcomes with matched budgets and cache policy. Report held-out results separately.
- [ ] **M6-02** Apply the common decision rule plus vetoes for any unresolved infrastructure failure in either arm and fewer combined P5 and R5 solves than the control. If it fails, retain the verified baseline defaults and report the regression. Do not tune against the revealed holdouts. Replace those tasks before any future blind comparison.
- [ ] **M6-03** Install from the guide on a clean target host. Run doctor, repeat the M1 boundary suite, M2 tool suite, M3 stop cases and six smoke runs under the M3-04 threshold (at least one verified patch each on P1 and R1), and M5 replay tests for shipped features. Require every applicable gate to pass with zero leaked containers or source changes. Tag only the tested revision. Publish generated artifacts externally alongside that tag.

**Required evidence** · Release tag, locked manifest, installation and cleanup guide, comparison report and known limitations.

## 4. Evaluation fixtures and evidence

| ID | Python task | ID | Rust task |
|---|---|---|---|
| P1 | Repair an off-by-one page boundary | R1 | Fix an empty-slice panic |
| P2 | Fix quoted multiline CSV parsing | R2 | Repair an ownership error without changing the public API |
| P3 | Update a renamed interface across modules | R3 | Propagate parse errors through a CLI with correct exit codes |
| P4 | Find a failure buried in noisy pytest logs | R4 | Repair a trait implementation in a multi-crate workspace |
| P5 | Preserve ordering and duplicates in a streaming transform | R5 | Fix a Unicode boundary bug in a streaming parser |

Run hidden checks against the exported patch in a fresh isolated environment. Keep expected outputs and grading decisions outside candidate control. For CLI fixtures, compare captured output externally. Reject out-of-scope edits. Include negative controls for no-op patches and test removal. Use separate deterministic stress tests for context, sandbox and protocol failures.

**Minimum evidence per run** · Task and revision, configuration hash, seed, start and end time, stop reason, patch hash, independent verdict, turns, malformed calls, edit misses, tool and hook time, generated and evaluated tokens, cached tokens, rebuild count, truncations and peak memory per GPU. Report verified solves per attempted task, verified solves per wall-clock hour, median time and worst cases. Record setup failures separately and show the total denominator.

**First development ticket** · Implement the Phase 0 manifest and one canned chat replay. Feed the same fixed schemas through a fake server and the pinned local server. Compare exact tool arguments, rendered token counts and timing fields. This isolates template and cache issues before any code can modify files.

## Technical references

- [llama.cpp server documentation](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md) covers cache_prompt, template rendering, tokenization, slot settings and response timings. Pin a commit in Phase 0 and test the actual chat route.
- [Podman run reference](https://docs.podman.io/en/latest/markdown/podman-run.1.html) describes mounts, private SELinux labels, resource limits and network modes. Validate rootless support locally.
- [Qwen3-Coder-30B-A3B-Instruct model card](https://huggingface.co/Qwen/Qwen3-Coder-30B-A3B-Instruct) gives the upstream architecture, context and tool format. It does not establish the behavior of a custom quantized fine-tune.
