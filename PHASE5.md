# Phase 5 · Finish and verify work reliably

**Experiment plan · December 13, 2026 · Proposed, ready for implementation**

Start by testing whether the harness can verify a confirmed patch within the original deadline when the agent stops early. Then test whether clearer workspace guidance prevents those stops. Keep the original experiments on hooks, context rebuilding and notes, with hooks first. Leave every experimental flag off until it earns adoption.

## 1. Evidence and limits

The scored Phase 4 run verified **14/24 attempts (58.3%)**, solved **6/8 tasks** at least once and solved **3/8** on every trial. It used 665.58 seconds, with a median of 26.24 seconds per attempt and 75.72 verified attempts per hour. The separate diagnostic checked the last confirmed patch for each of the ten remaining attempts. Nine passed the frozen grader after scoring. The official result stays 14/24.

| Stop mechanism | Trials | Later passes | Interpretation and first test |
|---|---|---:|---|
| Three denied file requests | P2-1, P2-2, P2-3 | 3/3 | The parser accepted the requests far enough to check their paths. Separate permission errors from malformed calls. Test bounded scope guidance. Strengthen CSV grading first. |
| Shell workspace rejected | R2-2, R4-1, R4-2, R4-3 | 4/4 | A previous checkpoint was useful. Each R4 run edited the adapter, attempted a protected write, then encountered a rejected shell snapshot. Preserve protection and test verification of the earlier checkpoint. |
| Three equivalent no-op edits | R3-2, R3-3 | 1/2 | R3-2 left the caller incompatible with the new parser return type. R3-3 had a passing patch. Test public compiler feedback after edits. |
| Generation limit of 30 | P3-2 | 1/1 | The last tree change was followed by 13 shell calls and two reads over about 41 seconds. Test a finish reminder after sustained inactivity. |

### What changes the priority

- **The same code received different outcomes.** I recomputed SHA-256 for all 24 exported patches. P3-2, R2-2 and R3-3 each matched a passing patch from the same task byte for byte. The 24 attempts produced nine distinct patch hashes. The nine later passes represent five task-specific patches. Avoid treating repetitions as independent discoveries.
- **The malformed counter is misleading.** All 14 recorded rejection events were `denied`, nine of them on P2. Zero recorded JSON syntax rejections and zero literal edit misses give little reason to change the tool schema or matching algorithm. Preserve the safety cap during the first comparisons.
- **The CSV grader has a blind spot.** All three P2 patches enable `skipinitialspace=True`. For input `a, b`, that drops the leading space in the second field. The frozen cases do not check this. The reference preserves it. A stronger check could rule out three apparent recoveries. The other six later passes are evidence for testing, never a forecast.
- **Context pressure did not trigger a stop.** Across 280 requests the maximum rendered input was 8,760 tokens, 26.7% of 32,768. Cached prompt tokens accounted for 92.33%. No request reached the planned 70% rebuild threshold. Long-context work needs a separate stress test.
- **The exact shell violation is unresolved.** The collector groups unapproved destinations, size limits and some invalid file types. The journal retains digests. It cannot identify which command or artifact caused an individual refusal. Do not assume Cargo caused all four or relax the sandbox based on that guess.

### Evidence to preserve

| Record | Location under the project root |
|---|---|
| Official baseline and traces | `evidence/M4/run-1797190681037448470/` |
| Independent checks outside scoring | `evidence/M4/diagnostic-1797191374174404386/partial.json` |
| Excluded pre-fix suite | `evidence/M4/run-1797190468536699943/` |
| Original inputs and grading policy | `benchmarks/v1/`, `agent_harness/benchmark.py` |
| Frozen comparison hash | `88114043cdfca48288bb1d2850c2109b0785d945319826b1c78aac314ccdf745` |

## 2. Prerequisites · M5-00

Start from an intact copy of the scored M4 evidence. Complete this milestone before trying to improve the score.

1. **Reproduce the audit.** Work on a copy. Rebuild SQLite from the journals, compare all 24 keys, patch identities, verdicts, token totals and times, and reproduce the 14/24 result. Keep archived M4 inputs and evidence immutable.
2. **Version the evaluation.** Create a new development fixture revision. Explicitly specify preservation of unquoted leading spaces in P2. Add cases for a space after a delimiter, multiple leading spaces, quoted spaces, doubled quotes and embedded CRLF. Run the three archived P2 patches and reference through these cases in fresh containers. Require rejection of the stripping behavior and acceptance of the reference. Keep the old score visible.
3. **Separate events from outcomes.** In `schema.py`, `agent.py`, `tools.py`, `journal.py` and `metrics.py`, preserve the original error code and add categories for JSON or schema failure, denied path, protected write, rejected collected tree, no-op, literal miss, request cap, wall deadline, context limit and infrastructure uncertainty. Keep the original breaker behavior for the control. Record the last changed checkpoint, requests since change and remaining time. Do not log raw commands, source text or private output in aggregate tables.
4. **Make the experiment runner enforce isolation.** Add a Phase 5 entry point reusing the M4 scheduler, sandbox, independent grader and audit. Require exactly one experiment flag or control. Declare which configuration fields each flag may change. Reject variant drift, duplicate keys and holdout IDs both at scheduling and immediately before launch. If instrumentation changes the helper or rootfs, requalify that image and freeze it for all variants.
5. **Run a new control.** Repeat deterministic controls and safety tests. Require all 40 expected outcomes, including holdout controls without model exposure. Recheck the known 87-test suite plus new regressions. Then run 24 development attempts with all features disabled on the revised grader. Use this control for adoption decisions. Preserve the original M4 score as historical context.

**Exit tests.** Replaying the M4 journals classifies 14 denied requests and no recorded JSON syntax errors, reproduces the four stop groups, and leaves the M4 verdicts unchanged. A synthetic setup error stays in the denominator. Missing telemetry or any unconfirmed operation invalidates a comparison. No feature reaches live scoring before passing its deterministic tests.

## 3. Ranked experiments

Each experiment starts from the same M5 control. Do not stack earlier winners into subsequent individual trials. Each live arm uses exactly 24 fresh attempts. The order reflects expected information value and engineering cost.

### 1 · Verify confirmed work at a safe stop

**Flag** `verify_on_stop` · **Depends on** M5-00 · **Question** Can the independent grader recognize completed work under the same budget without hiding why generation ended?

**Implementation.** Refactor `agent.attempt` so ordinary final answers and eligible stops use one finalization path. Keep the monotonic deadline active through patch export, reapplication, grading and cleanup. Record the original stop before verification. Close the session, confirm tool teardown, validate the journal and freeze the last durable tree. Reuse the existing independent verifier exactly once. Do not ask the model to try again or send it grader feedback.

| Condition | Required behavior |
|---|---|
| Retry breaker, request cap or pre-generation context guard | Consider the last confirmed nonempty patch if the check is configured and there is sufficient time. Never send request 31. |
| Explicitly discarded shell snapshot | Require a complete exit frame, a recognized collector refusal, a durable rejection outcome, unchanged checkpoint and confirmed teardown. Only the earlier confirmed tree is eligible. |
| Wall deadline, interrupted run, active container, torn record, pending intent, unknown outcome, counter mismatch or infrastructure fault | Skip verification. Preserve the original status and never promote the patch. |
| Empty patch, no configured check, or ordinary final answer already graded | No additional verification. |
| Grader fails, times out or teardown fails | Record the independent result. Never award a solve. Preserve the generation stop and distinguish infrastructure failure. |

For the initial guard, require at least five seconds remaining before starting the check, reserve two seconds for teardown, and cap the check at the lesser of 60 seconds and the remaining time minus that reserve. The hard deadline always wins. Freeze these thresholds before trials. Record skip reasons, remaining time and actual elapsed time. Require exact patch-hash agreement and final cleanup confirmation before counting a verified result.

**Tests.** Replay each of the ten stopped attempts with simulated clocks and stubbed outcomes. Exercise pass, failure, zero remaining time, exact guard boundary, corrupted checkpoint, refused workspace, unconfirmed cleanup and double-finalization. A scope refusal must never contribute bytes to the graded patch. No model requests or tool replays may occur during finalization. An operator check is required for general repository runs. Keep policy enforcement and verification separately visible.

**Measure.** Report normal completions, early-stop verifications, failures, skips, grading overhead and verified throughput. Compare normal completion rate separately to detect worse agent behavior. The diagnostic was outside the original deadline and cannot count as this experiment.

### 2 · Prevent avoidable workspace violations

**Flag** `scope_guidance` · **Depends on** M5-00 · **Question** Does an explicit workspace contract reduce rejected operations and improve normal completion?

Append one deterministic, bounded block to the initial task using the manifest. List editable files, protected public inputs, the approved public test command and the existing disposable build directory. Tell the agent that undeclared workspace outputs are rejected. Include no hidden test names, answers or inferred solutions. Use the same template across languages. Count the added tokens before generation. Keep all tool permissions, retry counts and snapshot checks unchanged.

**Tests.** Confirm prompt rendering is deterministic and contains only public information. Attempt absolute paths, undeclared writes, protected changes via shell, oversized files, links and an allowed build. Verify that every prohibited change is rejected exactly as in the control. A long input list must stay bounded and must not imply extra permissions.

**Measure.** Compare P2 denials, R2/R4 scope stops, total normal completions, prompt cost and all-task throughput. If denials fall but shell refusals persist, use typed collector reasons to design a follow-up. Do not broaden write access.

### 3 · Run lightweight public checks after edits

**Flag** `named_checks` · **Depends on** M5-00 and pinned offline check commands · **Original roadmap** M5-02, M5-03.

Run one approved public check after a successful content-changing edit or write. Start with a compile or type check for Rust and the public reproduction command for Python. Resolve names from a host-owned allowlist before the run. A repository file may select an approved name, never supply arbitrary host code. Keep hidden grading separate. Run checks against an isolated copy of the accepted tree, discard their filesystem changes, and report edit success separately from check failure. Keep the combined response within 4,000 characters and 1,200 tokens. Charge all check time to the existing deadline.

**Tests.** Reproduce the R3-2 caller mismatch and require the public check to surface the compiler failure. Disabled, unknown, failed and no-op edits run zero checks. A successful edit followed by a failing check runs exactly once and keeps the edit. Confirm a forged success message cannot grant a verdict. Verify bounded output and cleanup under timeout.

**Measure.** Track R3 compile regressions, repeated no-ops, time to first useful diagnostic, checks per edit and added Rust build time. Reject a throughput regression even if a single task improves.

### 4 · Prompt for completion after repeated unchanged work

**Flag** `finish_hint` · **Depends on** M5-00 · **Question** Can one reminder shorten loops without prematurely ending valid investigations?

After a real change and six subsequent completed tool calls without a changed tree, emit one concise reminder to finish if the task is resolved or identify the remaining concrete failure. Limit it to one per attempt. Use confirmed tree hashes. Rejected replies do not count. Do not force a stop, modify the breaker or treat a zero shell exit as proof.

**Tests.** Trigger once on the P3-2 trace. No reminder before a change, after only five calls, or when a new edit resets the count. A failing test may still lead to another edit. Request 31 remains forbidden. Verify R3-1, which took 29 requests and succeeded, as a regression case.

**Measure.** Compare requests and time after the last change, budget stops, normal completions and verified throughput. Defer this live arm if resources are limited. One observed cap event is weak evidence.

### 5 · Rebuild context deterministically

**Flag** `context_rebuild` · **Depends on** M5-00 and M0 replay counters · **Original roadmap** M5-01, M5-03, M5-04.

Keep the 32K control unchanged. Start assessing savings at 70% occupancy. Rebuild only when the next exchange needs room. Target 50% occupancy by replacing stale tool payloads first. Preserve system text, schemas, task constraints, call IDs, complete assistant/tool pairs and the six newest pairs. Recount before inference. If protected content cannot fit, stop and retain confirmed work. No model-generated summary.

**Tests.** Force at least two rebuilds under a small synthetic window. Compare repeated renders byte for byte, verify every call/result link and test protected overflow. Run a long debugging trace with and without the feature. Record cache hits, ordinary prefill and rebuild prefill separately.

**Measure.** Run the 24 normal development pairs and separate long-context stress cases. If the flag never activates in normal trials, report no evidence of ordinary benefit. Keep it off by default pending representative long-context evidence.

### 6 · Add optional working notes

**Flag** `workspace_notes` · **Depends on** M5-00 and an isolated scratchpad lifecycle · **Original roadmap** M5-02, M5-03, M5-04.

Provide one bounded, per-attempt scratchpad through the existing file tools. The current snapshot policy excludes `.agent_notes.md`. Route that exact virtual path to separate storage without weakening snapshot rules or adding a fifth tool. Treat notes as untrusted data. Never export, grade or automatically execute them. Do not enable rebuilding for this arm.

**Tests.** Put a false success claim and misleading commands in notes. Confirm no dispatch, grade change, patch difference or cross-run persistence. Exercise oversized notes, path aliases and cleanup after interruption. Use a multi-step stress trace to check whether the model resumes unfinished work with fewer rereads.

**Measure.** Track actual notes usage, rereads, repeated actions, token cost and normal completion. No use or no measurable gain leaves the feature disabled.

## 4. Run order and adoption rules

| Stage | New scored attempts | Cumulative | Decision |
|---|---:|---:|---|
| Revised control | 24 | 24 | Establish a fair benchmark after the CSV correction. |
| Safe-stop verification | 24 | 48 | First decision point. Review every newly verified checkpoint. |
| Workspace guidance | 24 | 72 | Separate prevention from recovery. |
| Named checks | 24 | 96 | Evaluate compiler feedback and build cost. |
| Finish reminder | 24 | 120 | Optional lower-evidence arm. |
| Context rebuilding | 24 | 144 | Include long-context stress separately. |
| Working notes | 24 | 168 | Finish the original three-feature comparison. |

The full plan is **144 candidate attempts plus 24 controls**. Omitting the finish reminder reduces the total to 144. The original named-check, rebuilding and notes arms still contribute 72 candidate attempts. At the Phase 4 pace, the full 168 attempts would take about 78 minutes of scored time. This is a planning estimate. Qualification, stress tests and reruns add time. Hooks may materially increase duration.

- Run P1, R1, P2, R2, P3, R3, P4, R4 in three rounds. Match task and trial keys. Keep the original GGUF, template, driver, 32,768-token context, one fresh slot, temperature 0, seed 42, 2,048-token generation cap, 30 requests, 1,200 seconds and output limits. Keep the same qualified environment and scoring protocol throughout. Record source and comparison hashes separately.
- Preserve all failures and all denominators. Record per-attempt transitions from control to candidate, including wins lost and gained. Show attempts verified out of 24, tasks solved at least once and three times, verified attempts per wall-clock hour, median time across all attempts and worst cases. Count from first start through last teardown. Include verification and hook costs. Report normal completion and recovered verification separately.
- Repeat the control if the environment, grader or nonexperimental behavior changes. Halt on uncertain execution or isolation failure. Preserve incomplete runs and never replace a failed pair with an extra sample.
- **Adopt only if** there is no safety regression, no loss of two or more solves on any one task, no reduction in verified throughput, and either more verified solves overall or equal solves with at least 10% lower median elapsed time. Use unrounded values. Keep flags off on a tie, incomplete data or ineffective activation. These are engineering decisions with three repetitions per task.
- Keep P5 and R5 outside all model calls until the Phase 6 candidate is frozen. Run the combined candidate only in a separately labeled comparison. A win by one variant cannot establish that two variants work together.

## 5. Evidence and handoff

Write new evidence under `evidence/M5/<suite-id>/`. Preserve the M4 directory structure and add a versioned experiment manifest, a paired comparison table and an adoption decision per flag. Store original termination reason, eligibility, skipped reason, checkpoint SHA-256, exported patch SHA-256, independent verdict, teardown confirmation, deadline margin and verification duration. Record scope, no-op, compiler and context counters separately. Store no raw shell output in aggregate reports.

| Gate | Required evidence |
|---|---|
| M5-00 | Reproduced M4 audit, CSV regression, qualified grader and new control |
| M5-01 | Two deterministic rebuilds, protected overflow, valid histories and prefill split |
| M5-02 | Notes isolation and named-check safety tests |
| M5-03 | 72 original candidate outcomes and matched control comparisons |
| M5-04 | Long debugging, expensive Rust build and bash-only patch stress cases with unchanged safety and deadline guarantees |
| M5-05 · proposed | Safe-stop eligibility matrix, ten historical replay cases and 24 live pairs |
| M5-06 · proposed | Workspace guidance safety regressions and 24 live pairs. Report the optional finish-reminder arm separately if run. |

**First implementation ticket**

Add a read-only M4 replay test that reconstructs the ten stopped cases and groups identical patches. Assert 14 denied requests, four discarded snapshots, nine later passes, one later failure and three stopped patches identical to official wins. Then implement the CSV regression and deadline-aware verification tests before modifying the live loop.
