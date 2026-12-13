# Phase 5 execution plan

**First commitment: 72 scored attempts.** Build a corrected control, test safe-stop verification, then test workspace guidance. At 48 attempts we can decide whether verification merits further use. At 72 we can compare recovery with prevention. Keep all flags off by default until the evidence supports a change.

**Status** · Planning only. No new trials have run. The accompanying `Phase5-Trial-Schedule.json` is a proposed input for the Phase 5 runner. The current Phase 4 CLI does not accept it.

## Ownership and handoffs

Proposed assignments assume the existing two-person workflow. Codex owns delivery and runs the Fedora jobs through FastMCP. Michael owns the decision about which changes enter the Phase 6 candidate. These assignments require no additional staff or per-run approvals.

| Owner | Responsibility | Handoff |
|---|---|---|
| Codex · engineering | Implement the runner, flags, isolated checks and regression tests. Keep the existing default behavior available. | Tested revision, change list and frozen configuration for each experiment |
| Codex · benchmark operations | Qualify the image, run one suite at a time, preserve failures and monitor both GPUs. | Immutable run directory and one outcome per planned key |
| Codex · evidence review | Rebuild the index from copied traces, check the original patches against independent verdicts and flag every lost solve. | Paired report with an enable, leave off or insufficient evidence recommendation |
| Michael · project owner | Review the recommendations, safety exceptions and tradeoffs. Select the Phase 6 candidate. | Recorded feature decisions and any follow-up priorities |

The three Codex roles describe work performed by the same assistant. Independent verification comes from the separate grader and trace reconstruction. No human review is presumed complete.

## Run sequence

The table follows the latest decision matrix. It splits the former 5F block into notes, then rebuilding. Dependencies are technical prerequisites. An earlier experimental feature never has to win before another is tested.

| Stage | Delivery owner | Depends on | Only flag enabled | New scored trials | Full cumulative |
|---|---|---|---|---:|---:|
| 5A.0 · Evidence and grader | Codex | Archived M4 suite and diagnostic | None | 0 | 0 |
| 5A · Revised control | Codex | 5A.0, qualified image and runner | None | 24 | 24 |
| 5B · Verify safe stops | Codex | 5A, durable checkpoint and deadline tests | `verify_on_stop` | 24 | 48 |
| 5C · Explain workspace rules | Codex | 5A, validated public manifest | `scope_guidance` | 24 | 72 |
| 5D · Public checks | Codex | 5A, pinned public commands | `named_checks` | 24 | 96 |
| 5E · Completion reminder, optional | Codex | 5A, successful-run replay | `finish_hint` | 24 | 120 |
| 5F.1 · Working notes | Codex | 5A, isolated scratchpad tests | `workspace_notes` | 24 | 144 |
| 5F.2 · Context rebuilding | Codex | 5A, replay counters and long-trace tests | `context_rebuild` | 24 | 168 |
| 5G · Release decision | Michael, with Codex evidence | Audited results for all scheduled arms | None | 0 | 168 |

**Budget.** The first 72 attempts take about 33 minutes at the measured M4 pace. Required work totals 144 attempts, about 67 minutes. Including the optional reminder yields 168 attempts, about 78 minutes. These are scored runtime estimates based on 665.58 seconds per 24 attempts. Engineering, image qualification, deterministic controls, stress tests, audits and any replacement suites add time. Extra compiler checks can increase runtime. The 72 attempts for checks, notes and rebuilding are already included in the totals.

## Ticket checklist

Each stage has a deterministic test gate before the GPU run. For every intervention, passing its specific tests is necessary for adoption. The shared release rule below also applies.

### 5A.0 and 5A · Make the comparison trustworthy

1. **Replay the ten stops first.** Use a copy of `evidence/M4/run-1797190681037448470/` and the checks in `evidence/M4/diagnostic-1797191374174404386/partial.json`. Reproduce the 14/24 historical score, 14 path denials, four discarded snapshots, nine later passes and three stopped patches identical to official wins. Keep the original evidence immutable.
2. **Correct P2 in a versioned fixture set.** Specify preservation of unquoted spaces. Test a leading space after a comma, multiple spaces, quoted spaces, doubled quotes and embedded CRLF. Require the reference to pass and all three archived P2 patches to fail the stripping case. Never rescore the historical suite.
3. **Separate reasons from verdicts.** Update the journal, metrics and report to distinguish invalid syntax, denied path, protected write, discarded tree, no-op, edit miss, request limit, wall deadline and uncertain execution. Require the replay to show zero JSON syntax errors. Preserve original breaker behavior for the control.
4. **Build the runner.** Add a Phase 5 entry point and a validator for the accompanying schedule. Enforce exactly zero flags for control and one per candidate. Reject a holdout at scheduling and launch, a missing pair, a duplicate key or a configuration difference outside the declared flag. Pin all nonexperimental settings and test disabled features against the same scripted exchanges.
5. **Qualify before scoring.** Pass the 87 existing tests plus new regressions. Require 40/40 deterministic fixture controls, including holdouts without model exposure. Repeat image isolation and tool checks. Verify that a synthetic setup failure remains in the denominator and prevents adoption.
6. **Run A.** Require 24/24 unique terminal outcomes, a clean independent audit, complete device telemetry and zero unresolved infrastructure failures. Write the new control ID and hashes into every candidate manifest. No minimum solve count applies to this control.

### 5B · Verify the last confirmed patch

**Build** · Route ordinary completion and eligible early stops through a single finalization path in `agent.py`. Preserve the original stop reason. Require a confirmed session close, no pending intent, a durable nonempty tree change, an independent grader and matching patch hashes. Never replay a call or feed hidden checks to the model.

**Pass before launch** · Replay all ten stopped cases. Test success, failed checks, timer boundaries, interruption, incomplete journal, cleanup failure and duplicate finalization. At exactly five seconds remaining, allow a check capped at three seconds. Below five, skip. Otherwise cap at the lesser of 60 seconds and remaining time minus two seconds. Count teardown inside the original deadline. A discarded shell tree can never enter verification. Only the preceding checkpoint is eligible after explicit refusal and confirmed cleanup. Any uncertainty blocks promotion.

**Live evidence** · Audit each newly verified patch. Report ordinary completions, attempted recoveries, successful recoveries, skips and grader time separately. Require zero unsafe promotions. If no eligible stop occurs, record insufficient evidence. Do not treat the nine historical diagnostic passes as a target.

### 5C · Prevent workspace violations

**Build** · Add one bounded, deterministic block to the task with editable files, protected public inputs, the public test command and the disposable build directory. Count it against the prompt budget. Keep enforcement and retry limits unchanged.

**Pass before launch** · Confirm no hidden answers or test paths leak. Test denied paths, protected writes, oversized files, links, allowed builds and long file lists. Require rejection of every prohibited operation.

**Live evidence** · Compare path denials, discarded snapshots, ordinary solves and prompt cost against A, with separate rows for P2, R2 and R4. Require fewer targeted scope stops or denials to support the prevention claim. Do not add C's gains to B's. Seven historical scope stops overlap the nine later passes.

### 5D · Surface public compiler and test failures

**Build** · After a content-changing edit or write, run one host-approved public check on a disposable copy. Preserve the edit when its check fails. Keep all check time within the original deadline.

**Pass before launch** · Reproduce the R3-2 caller mismatch. Require the compiler diagnostic, exactly one run on a successful change and zero runs on a disabled, unknown, failed or no-op edit. Reject arbitrary command names. Enforce 4,000 characters and 1,200 tokens for the combined reply. A forged passing message must never change the independent verdict.

**Live evidence** · Report check count, time to first useful diagnostic, repeated no-ops, R3 outcomes and total build time. Include a separate expensive Rust build stress case. A slower verified throughput fails the release rule.

### 5E · Pilot a completion reminder only if useful

**Build** · Emit at most one reminder after six completed tool outcomes without a tree change following a real edit. Reset on change. Rejected requests do not advance the counter. Never force completion.

**Launch decision** · Include this optional arm if A contains at least one stopped attempt that could receive a reminder before another turn and the historical replay passes. Otherwise record the skip before scoring. On M4, expect six successful runs and three stopped runs with a subsequent turn to be exposed. R3-2 reached the threshold on its terminal no-op and must receive no additional request.

**Live evidence** · Compare requests and time after the last change. Review every lost solve, particularly R3-1, which originally needed 29 requests. Require an observed reduction in redundant work to support the reminder hypothesis.

### 5F.1 · Isolate working notes

**Build** · Add one bounded per-attempt virtual notes file. Keep it out of exported snapshots and hidden checks. Keep context rebuilding off.

**Pass before launch** · Prove that false success claims, instructions in notes, aliases, oversize writes and interruption cannot affect the verdict, trigger commands, leak between runs or change the patch. Run a multi-step stress replay.

**Live evidence** · Report actual notes use, rereads, repeated actions and token overhead. Zero use means insufficient evidence, even if unrelated trials improve.

### 5F.2 · Rebuild context under pressure

**Build** · Assess at 70% occupancy and rebuild only when the next exchange requires space. Target 50% while protecting the task, constraints, system text, schemas and six newest complete pairs. Keep notes off.

**Pass before launch** · Force two rebuilds on a small synthetic window. Require byte-identical replays, valid call IDs, complete pairs and a safe context-limit stop when protected content cannot fit. Run a separate long debugging trace with and without rebuilding. Record ordinary and rebuild prefill separately.

**Live evidence** · Report activations, cache use and constraint retention. The M4 maximum was 8,760 of 32,768 tokens. Keep the feature disabled if the normal suite never exercises it. Stress results remain separate.

## Shared operating rules

- Each suite runs three rounds of P1, R1, P2, R2, P3, R3, P4, R4. Each attempt gets the original clean commit, a fresh process and an empty slot. Use the same model, driver, template, offline image, seed 42, temperature 0, 32,768-token context, 2,048-token generation limit, 30 requests and 1,200 seconds.
- Run serially on the dual-GPU workstation. Keep P5 and R5 sealed from all model calls until Phase 6. Keep the original bash-only patch stress case alongside the Rust build and long trace. These three stress cases do not enter solve or throughput totals.
- Stop on isolation failure, uncertain execution or unconfirmed cleanup. Retain every recorded failure. Mark an incomplete or unauditable suite ineligible, correct the cause and start a new suite ID. Never replace an individual failed pair. Rerun A if the grader, environment or nonexperimental behavior changes.
- After each 24 attempts, reconstruct the SQLite index from copied traces. Verify all paired keys, checkpoint and patch hashes, terminal events, verdicts, token counts and GPU samples. Record time from first launch through last teardown, including verification and gaps.

## 5G · Decide what advances

For each candidate, Codex supplies Michael with the 24 matched outcomes, gained and lost solves, per-task counts, verified solves per wall-clock hour, median elapsed time over all attempts, activation count, worst case and safety findings. Use unrounded values.

**Advance only when all four conditions hold.**

1. Complete evidence, meaningful activation and zero safety regressions.
2. No task loses two or more verified solves out of three.
3. Verified solves per wall-clock hour are at least the control rate.
4. The candidate verifies more attempts, or ties on solves and lowers median elapsed time by at least 10%.

Record **advance**, **leave off** or **insufficient evidence** with a reason. Do not combine winners or change defaults as part of an individual comparison. Michael selects the candidate configuration for the separately labeled Phase 6 evaluation.

**Deliverables** · Under `evidence/M5/<suite-id>/`, retain the frozen manifest, schedule, qualification, journals, patch identities, verdicts, telemetry, SQLite index and audit. Under `evidence/M5/comparisons/<control-id>/`, keep the paired table and decision log. The first review is after A+B, the second after A+B+C, and the final review follows the remaining scheduled arms.

**Project references** · `Phase5-Decision-Matrix.md`, `PHASE5.md`, `Phase5-Failure-Evidence.csv`, `Phase4-Results.md` and `Agent-Harness-Plan.md`. The new schedule is a planning artifact. No GPU run or implementation change is implied.
