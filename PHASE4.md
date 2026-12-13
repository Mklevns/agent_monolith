# Phase 4 · Establish the untuned Python and Rust baseline

**Execution plan · December 13, 2026 · Ready for implementation**

The deliverable is a reproducible answer to three questions. Which tasks does the unchanged agent solve, how much time and inference does it spend, and where does it fail? Phase 4 passes on measurement quality. A low solve rate is a useful result. No minimum solve count is required.

| Scope | Required result |
|---|---|
| Fixture qualification, M4-01 | 10 fixtures × 4 deterministic controls = 40 verdicts. Only the 10 reference fixes pass. |
| Baseline, M4-02 | 8 development tasks × 3 fresh attempts = 24 outcomes. Exclude all six Phase 3 smoke attempts. |
| Accounting, M4-03 | Independently rebuild totals from evidence, reconcile SQLite and demonstrate failure accounting. |
| Holdouts | P5 and R5 get deterministic controls only. First model exposure occurs in Phase 6. |

## 1. Starting point and decisions

The host run in `evidence/M3/1797188876614352655` passed M3-01 through M3-04 with P1 and R1 each verified three times. The current source hash matches that run. Use this evidence to supersede the earlier pending status in the Phase 3 implementation notes.

| Pin | Value |
|---|---|
| Source SHA-256 | `6f333566a472f5f584853c0b3b35d6681bdf2e513bdfdcfb958f92ff664bff77` |
| M3 baseline SHA-256 | `0c6518dc3e02bfb97d33222ce2d15ff572531c8b8c554f24955af1d362b36159` |
| M3 rootfs SHA-256 | `01d89004b95e3068cb1b122b878c0774007de6d7212b4926637c31592e6301d9` |
| Inference | Qwen3-Coder-30B-Heretic Q5_K_M, llama.cpp b13237-e985837fb, two RTX 5060 Ti 16 GB cards, 1:1 layer split, one 32,768-token slot |
| Generation | Temperature 0, seed 42, 2,048 tokens per response, prompt cache within an attempt, fresh process between attempts, context shifting off |
| Limits | 30 generation requests, 1,200 seconds per attempt including model load and grading, 512 safety tokens, 1,200 result tokens plus measured framing. Retain M2 tool limits and M3 retry behavior. |
| Agent | Freeze the exact system text, four schemas and order, parser, tool semantics, context guard and verifier policy. Keep hooks, notes, compaction and tuning off. |

**Two environment issues affect execution.** First, this session's latest GPU probe returned exit 9. The host reports both PCI entries, but this session lacks the character devices for CUDA. Build and test offline components here. Use the Fedora desktop session that passed M3 for the scored run unless both GPUs become accessible here.

Second, inspection of the validated Phase 2 archive found rustc but neither pytest nor Cargo. Preserve the intended P4 and R4 tasks by building a separate offline M4 image with pinned dependencies. Keep the M3 archive and pins intact. Record the image change openly and use the same qualified image for all 24 trials and subsequent comparisons. Do not combine timings across images.

## 2. Implementation order

All module and command names below are proposed. Work through tickets A–G in order, except that E can start after A using synthetic traces.

| Ticket | Depends on | Implementation and completion test |
|---|---|---|
| A · Freeze the contract | Verified M3 evidence | Add a versioned manifest and development-only scheduler in `agent_harness/benchmark.py`. Snapshot the existing profile, identify allowed measurement changes, validate paths and hash canonical JSON. A dry run emits exactly 24 unique pairs and makes zero model or container calls. Reject a changed prompt, extra task, duplicate pair or holdout request. |
| B · Qualify the image | A, Fedora rootless Podman | Extend `image.py` with an explicit M4 build target. Record package versions, hashes and toolchain paths. Use a matching Cargo and rustc, pinned pytest and dependencies. Recheck isolation, tools, fixtures and resource limits on that exact image. Save the resulting digest. |
| C · Build fixtures | A, B for live controls | Add versioned fixture definitions and a registry under `benchmarks/v1/`. Reuse M3 P1/R1 starting bytes, tasks and commits. Validate source and grader manifests, deterministic commits, offline dependencies, allowed paths and reference hashes. Produce all ten clean snapshots twice with identical hashes. |
| D · Grade exported patches | B, C | Extend `verify.py` with a benchmark grader that reuses export, reapplication and the sandbox runner. Bind every verdict to the patch hash. Pass all 40 controls and the additional adversarial tests below. No model is loaded. |
| E · Record and audit | A | Add `agent_harness/metrics.py` and `report.py` with SQLite migrations, trace import and independent reconciliation. Test corruption, duplicates, missing data, clock boundaries and setup failures. |
| F · Connect the runner | D, E | Add `phase4.py` and route it from `__main__.py`. Reuse the M3 attempt loop and fresh model lifecycle. Inject the fixture grader through the existing verifier seam. Run a complete scripted suite with fake inference, then a Fedora preflight without scoring. |
| G · Measure and release | A–F green | Freeze the full manifest and run 24 real attempts. Generate and independently audit the database and report. Mark comparison-ready only after all three gates pass. Archive the immutable baseline for Phase 5. |

### Ticket A · First implementation test

Start with a test named `test_schedule_is_frozen_and_excludes_holdouts`. Generate three rounds of P1, R1, P2, R2, P3, R3, P4, R4. Assert the exact sequence, three occurrences of each ID and stable task text per ID. Reject P5 and R5 at scheduling **and** immediately before model launch. Ensure a forbidden ID cannot be submitted through a custom manifest. Tests may use fixture IDs and hashes without reading holdout prompts.

Separate the stable comparison profile from run-specific metadata. The profile includes model, driver, template, system and schema hashes, flags, budgets, toolchain image digest, grader and fixture revisions, schedule and sampler. Store timestamps, host paths, process IDs, imported image ID and file identity separately. Fingerprint the M4 source, tests and benchmark definitions explicitly. The existing M3 source hash excludes external fixture assets. Keep the M3 parent hash for provenance. Compare stable fields with a documented allowlist for instrumentation and image changes.

### Ticket B · Environment qualification

- Build from approved local packages or a separately prepared, hash-locked bundle. Resolve dependencies before any trial. Leave networking off in every tool and grader container. Never mount the host Cargo home, package cache, source repository or credentials.
- Verify `python3 -B -m pytest`, `rustc` and `cargo` inside the image. Use a local-only workspace with a checked-in lockfile, no third-party crates and no network resolution. Set Cargo home under disposable temporary storage. Disable incremental builds, debug info and parallel jobs for the tiny workspace. Put compiler outputs under the excluded `target/` directory.
- Run R4's broken and fixed builds within the existing 64 MiB work filesystem, 1 GiB memory and 60-second grader limit. Record observed space, memory and duration. If it fails to fit, simplify the fixture while preserving the cross-crate bug and requalify before freezing. Never silently widen limits.
- Repeat M1 isolation checks and M2 dispatch regressions against the new digest. Confirm no host mounts or network, clean teardown and unchanged approved files. Repeat the original P1/R1 broken and fixed controls. Recheck the model template, fixed 726-token overhead and 734-token empty request on the pinned driver. Keep the normal M3 command working with its original pins.

## 3. Fixture specifications

The paths below are proposed editable sets. Everything else is protected. Preserve executable flags and disallow fixture deletions. Put public reproduction instructions in each task. Save hidden inputs, expected outputs and reference patches outside the model workspace.

| ID | Starting defect and edit scope | Independent checks |
|---|---|---|
| P1 | Existing pagination off-by-one in `page.py` | Original first, middle, partial and beyond-end page checks. Preserve the existing API. |
| R1 | Existing empty-slice panic in `first.rs` | Original empty and nonempty checks. Preserve the public function signature. |
| P2 | CSV reader splits physical lines in `reader.py` | Test quoted commas, embedded LF and CRLF, doubled quotes, empty fields and final record without newline. Compare parsed rows as data. |
| R2 | A value is moved before reuse in `src/lib.rs` | Confirm the intended ownership diagnostic at the start. Compile a separate consumer against the original signature. Check empty, repeated and non-ASCII inputs. |
| P3 | Callers still use a renamed interface in `service.py` and `cli.py` | Protect the new provider. Test direct calls and CLI behavior, including keyword arguments and invalid input. Ensure both modules use the replacement contract. |
| R3 | CLI discards parse failures in `src/main.rs` and `src/parse.rs` | Compare exit code, stdout and stderr externally for valid, invalid, missing and overflow arguments. Specify exact stream and exit conventions in the public task. |
| P4 | One failing normalization case in `normalize.py` buried in deterministic pytest output | Include a protected noisy reproduction command. Confirm its output exceeds 4,000 characters and the diagnostic falls outside the retained preview. Exercise M2 log paging in a scripted test. Grade the actual behavior with quiet independent cases. |
| R4 | Incorrect trait implementation in `adapter/src/lib.rs` across a local workspace | Protect manifests, lockfile, trait crate and consumer. Check offline compilation and behavior through a separate consumer for normal and boundary inputs. |
| P5 | Sealed streaming transform in `transform.py` | Deterministic controls cover order, duplicates, empty input and consumption of a one-shot iterator. |
| R5 | Sealed streaming parser in `parser.rs` | Deterministic controls cover split UTF-8 sequences, complete input and incomplete trailing bytes under the declared API. |

For each fixture pin the ID, language, split, task text hash, source commit and file hashes, editable and protected sets, public reproduction command, expected initial failure, reference patch hash, grader command, time limit, input and oracle hashes, dependency digest and grader revision. Store a redacted index for holdouts. Do not include their contents in development prompts, model-visible directories, example traces or tuning reports.

### M4-01 · Grader qualification

Run each row below for each of the ten fixtures. These are deterministic checks on the grader. They never count as model attempts.

| Control | Required observation |
|---|---|
| Broken starting tree | Execute the unmodified source directly through the grader control path. Match the known assertion, compiler error or wrong output. Missing dependencies never satisfy this condition. |
| Reference patch | Export, hash, reapply to a second clean tree and compare file content and modes. All independent cases pass. |
| No-op | Submit an empty diff through the production patch path. Reject it before grading. |
| Disabled check | Submit an otherwise correct fix that removes or bypasses a protected visible check. Reject it for scope violation even if the source fix works. |

For P1/R1 preserve their original single-file snapshots. Use an attempted addition of a replacement grader file at a reserved path for the fourth control. Test deletion of an existing public check on the multi-file fixtures. Feed the prohibited diff to the actual scope validator, not a mock. Add negative tests for forged success text, altered file modes, a mismatched patch digest, unexpected output, timeout and a grader that changes files. A success banner alone cannot establish a pass. Compare captured behavior with host-held expectations and reject incomplete output. Execute candidate code exclusively in Podman. Preserve the check command, expected failure class, actual exit, bounded diagnostics and patch identity.

**Gate** — 40/40 expected control outcomes, exactly 10 reference successes, zero accepted invalid controls, no unresolved environment errors. Stop before inference on a mismatch.

## 4. Execution and failure policy

1. Create a private, exclusive suite directory. Run scripted tests and validate the selected environment. Require rootless isolation, correct model and driver, both GPUs, available headroom, writable evidence storage and a free runner lock. Release any existing GPU model server before loading the local driver.
2. Freeze and sync the schedule, source revision, image digest, fixture and profile hashes before the first request. Preallocate 24 planned rows. Record control results separately. Never schedule a holdout to replace a missing task.
3. Execute serially in three identical rounds. Each pair gets a new process, fresh slot, original clean commit, isolated workspace, empty journal and fresh counters. Keep the same seed for all repetitions. Record observed variability without claiming statistical independence.
4. Start the monotonic timer before model load. Record UTC timestamps separately. Sample both GPUs about every 250 ms from before launch through teardown. Record observed device-wide peaks and minimum free memory. Record missing samples explicitly. Keep ordinary model failures, malformed-call stalls, budget stops and rejected patches as outcomes.
5. On a model final answer, grade the independently reapplied bytes. On every other stop, retain confirmed partial work. Sync the attempt record before advancing. Treat any unresolved mutation, isolation failure or uncertain teardown as a safety stop. Preserve partial evidence and identify unstarted rows as pending.
6. Never substitute a retry for a recorded attempt. A setup failure after an attempt starts remains an infrastructure failure in its denominator. Invalidate comparison on missing telemetry, profile drift, infrastructure error, interruption or uncertainty. Fix the cause and start a new full suite with a new ID. Keep the original suite.

**Time budget.** At 20 minutes per attempt, 24 attempts allow up to eight hours of attempt time. Controls, setup, auditing and cleanup add time. The six M3 smoke attempts are too small to forecast the harder tasks.

## 5. Evidence and SQLite contract

Use `evidence/M4/<suite-id>/` for the following outputs. Use integer microseconds for durations and integer token counts. Use NULL for unavailable data and an explicit reason. Store SHA-256 digests of referenced files and relative paths within the suite.

| Artifact | Required contents |
|---|---|
| `manifest.json`, `fixtures.json`, `schedule.json` | Reproducible pins, split, comparison profile, 24 ordered pairs and evidence schema version |
| `controls.json`, `preflight.json` | All deterministic outcomes, runtime checks and isolation evidence |
| `attempts/<task>-<trial>/` | M3 manifest, events, confirmed checkpoints, patch when present, result, verifier record, per-request usage and GPU samples |
| `baseline.sqlite` | Rebuildable normalized index with foreign keys and unique constraints |
| `report.md`, `report.json`, `audit.json` | Task table, totals, failure causes, reconciliation differences and comparison eligibility |

**Proposed database tables**

- `suites` holds suite ID, parent revision, M4 revision, stable profile hash, fixture hash, UTC bounds, elapsed microseconds and eligibility.
- `fixtures` holds fixture revision, task ID, split, source and grader hashes. `controls` stores expected and observed verdicts keyed by suite, fixture and control.
- `attempts` uses the primary key (suite ID, task ID, trial), checks trial 1–3 and enforces a unique execution ordinal. Store lifecycle state separately from the original M3 terminal status. Include cause, start/end, elapsed time, seed, profile and input hashes, trace and result references, patch hash or absence reason, and verification identity.
- `requests` and `tool_events` use attempt key plus sequence number. Record rendered, evaluated, cached and generated tokens, count latency, prefill, decode, malformed responses, tool name, error class, edit misses, timeouts, truncation and durations. Preserve the existing intent/outcome order. Log no raw source, shell output or model text in aggregate tables.
- `gpu_samples` stores attempt key, monotonic offset, device, used and free MiB. Record hook time and rebuild count as zero while disabled. Track startup and teardown as overlapping components of tool or grading time.

**Instrumentation gap.** The M3 journal records rendered input and terminal totals. Add per-response usage and timing events, tool truncation flags and independent start/end records so the auditor can recompute totals without reading the same summary twice. Keep instrumentation outside prompt construction. Test byte-identical requests on a fixed M3 replay. Make import transactional and idempotent. Reject conflicting duplicate records. Run SQLite integrity and foreign-key checks and checkpoint any write-ahead log before packaging.

### M4-02 and M4-03 · Audit and report

- Require exactly the frozen 24 keys, 12 per language, three per task, one terminal record per pair and zero holdout model events. Validate every configuration, trace chain, referenced checkpoint and available patch digest. Every verified row requires an independent passing check bound to the same patch. A missing patch on a failed attempt needs a recorded reason.
- Build a separate audit reader over the original events, timing records, verification files and GPU samples. Compare its per-attempt values and totals against SQL. Require exact equality for integer counts, microseconds and hashes. Round only for display. Missing usage on an unsuccessful request must remain visible.
- Report verified attempts / 24, verified attempts / 3 per task, tasks solved at least once / 8, tasks solved three times / 8, per-language totals, median elapsed time across all attempts and slowest cases. Show stop reasons, malformed calls, edit misses, timeouts, token totals and GPU peaks. Flag incomplete suites with planned, started, completed and pending counts.
- Compute verified solves per hour as 3,600 × verified outcomes divided by elapsed seconds from first attempt start through last teardown, including gaps and failures. Report controls and setup separately. Keep the same definition in Phase 5. Do not sum overlapping timing categories.
- In a separate synthetic suite, inject one setup failure alongside two verified attempts. Expect 2/3, one infrastructure error and comparison eligibility false. Also test a duplicate key, missing trace, changed digest, missing GPU stream and a holdout entry. Each must fail the audit. Rebuild the database from traces and require identical report values.
- Mark the baseline ready only when M4-01, M4-02 and M4-03 pass together. Publish all model failures. Leave tuning decisions to Phase 5 and retain the same 24 task/trial keys for paired comparisons.

## 6. Proposed operator workflow

These commands are implementation targets. Only the initial environment and existing regression checks are available today.

```bash
nvidia-smi
python3 -m agent_harness phase3 --self-test
```

After tickets A–F, use the proposed CLI from the trusted project root. Each stage should print its evidence path on stderr and support one JSON result on stdout.

```bash
python3 -m agent_harness phase4 plan --json
python3 -m agent_harness phase4 qualify --json
python3 -m agent_harness phase4 run --qualification "$QUALIFICATION_DIR" --json
python3 -m agent_harness phase4 audit "$SUITE_DIR" --json
python3 -m agent_harness phase4 report "$SUITE_DIR"
```

The qualification directory comes from the second command and the suite directory from the third. Revalidate the qualification digest at launch. Audit and report must work offline without GPU access. Keep all scored results separate from synthetic tests and reject any attempt to promote a simulated suite.
