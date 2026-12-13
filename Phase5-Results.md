# Phase 5 · Experiment results and release recommendation

**Advance safe-stop verification alone to the Phase 6 comparison.** It verified 21/24 attempts (87.5%) against 13/24 (54.2%) for the corrected control. It gained eight matched outcomes and lost none. Verified throughput rose 76.6%, from 59.61 to 105.26 solves per hour. The median attempt took 2.21 seconds longer. No experimental flag has been made a production default.

The verified total includes **14 ordinary completions and seven independently checked early stops**. The gain of eight includes one additional ordinary completion. The test suite contains eight repeated development tasks. It cannot establish an 87.5% success rate on new repositories.

## Results by intervention

| Stage | Single intervention | Verified | Gains / losses | Solves/h | Median s | Recommendation |
|---|---|---:|---:|---:|---:|---|
| 5A | Corrected control | 13/24 | — | 59.61 | 24.74 | Reference |
| 5B | Verify confirmed work at safe stops | 21/24 | 8 / 0 | 105.26 | 26.95 | Advance first |
| 5C | Explain workspace permissions | 15/24 | 4 / 2 | 76.98 | 24.78 | Eligible, keep separate |
| 5D | Automatic public checks | 10/24 | 2 / 5 | 50.70 | 24.14 | Leave off |
| 5E | Completion reminder | 10/24 | 2 / 5 | 45.94 | 26.54 | Leave off |
| 5F.1 | Working notes | 8/24 | 2 / 7 | 33.71 | 26.62 | Leave off |
| 5F.2 | Context rebuilding | 13/24 | 3 / 3 | 65.90 | 27.65 | Insufficient evidence |

Each candidate used one flag against the same control. Gains and losses compare the same task and round. Each comparison required no safety regression, no loss of two or more solves on one task, no throughput decline, and either more solves or equal solves with a median time improvement of at least 10%. Every arm used the frozen 32K, single-slot model profile. The campaign recorded 1,989 model requests across 168 scored trials in 87 minutes 43 seconds of summed suite time. This excludes qualification, regression runs, audits and the interrupted run.

## Task-level evidence

Each cell counts independent passes in three trials.

| Task | Control | Safe stop | Guidance | Checks | Reminder | Notes | Rebuild |
|---|---:|---:|---:|---:|---:|---:|---:|
| P1 · Pagination | 3 | 3 | 2 | 3 | 3 | 0 | 3 |
| P2 · Quoted CSV | 2 | 3 | 1 | 3 | 0 | 0 | 0 |
| P3 · Interface migration | 2 | 3 | 3 | 1 | 2 | 1 | 2 |
| P4 · Noisy pytest | 2 | 3 | 3 | 3 | 2 | 3 | 3 |
| R1 · Empty slice | 3 | 3 | 3 | 0 | 3 | 3 | 3 |
| R2 · Rust ownership | 1 | 3 | 3 | 0 | 0 | 1 | 2 |
| R3 · Rust CLI | 0 | 0 | 0 | 0 | 0 | 0 | 0 |
| R4 · Cross-crate trait | 0 | 3 | 0 | 0 | 0 | 0 | 0 |

**R3 is the remaining consistent failure.** Across 21 trials, 19 ended at the repeated-edit breaker and two at workspace rejection. In all three 5B cases the agent changed the parser to return a Result but left the caller trying to print it directly. Independent compilation rejected all three with E0277. A future development-only experiment could give one focused caller diagnostic after a signature change. Keep that separate from the Phase 6 candidate.

## Why the flags differed

- **Safe stop.** Ten eligible stops were graded. All three P2, one R2 and three R4 patches passed. All three R3 patches failed. The checks took 0.54–0.71 seconds each with more than 1,080 seconds left when started. The grader used the last durable checkpoint after cleanup, with no extra generation. Four successful recoveries followed discarded shell outputs. In every such case the retained tree matched the preceding confirmed tree. Failures of cleanup or uncertain operations remain ineligible.
- **Workspace guidance.** Path denials fell from 13 to 12 and discarded snapshots from five to three. It met the decision rule but lost P1-1 and P2-2. Its four gains were also gains in 5B. There is no evidence for adding the two improvements together. If desired, qualify their interaction as a separate development experiment before unsealing holdouts.
- **Public checks.** The 42 checks consumed 26.15 seconds. They caught the archived R3 mismatch, yet Rust finished 0/12. R1's checks passed before later workspace refusals. The control won all three R1 cases. This fails the per-task rule, independent of runtime.
- **Reminder.** Four control stops could receive a reminder, so the optional arm ran. Five reminders fired. Requests after the last tree change fell from 170 to 150, while the score fell by three. Reduced activity alone is insufficient.
- **Notes.** The agent wrote notes only in the three P4 attempts and never read them back. The live workload demonstrated no reuse. Scripted tests verified read/edit behavior, isolation, limits and exclusion from patches.
- **Rebuilding.** The largest prompt in this arm was 8,615 tokens. Rebuilding never activated. A separate synthetic driver replay forced two rebuilds from 12,121 to 7,988 and 19,373 to 7,657 tokens. Both preserved the initial instruction and newest six complete pairs. The replay measured 1.23 and 1.12 seconds of post-rebuild prefill. These probes show feasibility only. Even with no activation this arm exchanged three gains for three losses, illustrating variability between runs.
- **Telemetry.** Across the full campaign 99 rejected requests were denied paths and three were unsafe paths. There were no recorded JSON syntax errors. The SQLite compatibility field named malformed excludes denied paths but still includes those three unsafe paths. Use the event codes for interpretation.

## Qualification and deviations

Phase 4's 14/24 remains historical. A copied audit reproduced it. The new P2 fixture explicitly protects spaces after separators and rejected all three archived patches. During initial qualification the R4 public command ran its tests successfully and then failed because the offline image lacked rustdoc. The revised public script limits Cargo to tests. The R3 public script now asserts valid and invalid argument behavior, including the expected exit 2. Both revisions apply equally to all arms. No original fixture was overwritten.

All 103 automated tests passed, along with 40 deterministic grader controls. Public reference commands ran in isolated containers. Off-score checks included a shell-only edit and independent verification, the archived Rust compile failure, an offline Cargo build and the synthetic long replay. P5 and R5 received deterministic controls only, with zero model attempts.

An initial control campaign stopped during its sixth trial after temporary Git initialization failed with exit 128. The exact cause was not reproduced in 25 follow-up probes. The incomplete campaign is excluded in full. The replacement campaign used a private project temporary directory. All seven suites completed with 24 distinct pairs each. Separate reconstruction matched all seven SQLite tables per suite, checked qualified manifests, budgets, checkpoint identities and independent verdicts. No benchmark default or Phase 6 holdout was changed.

## Evidence and next decision

- Scored campaign: `evidence/M5/run-1797192848920572560/`
- Qualification: `evidence/M5/qualify-1797192473196262231/`
- Excluded control: `evidence/M5/run-1797192583985293880/`
- Comparison profile: `e132c540f7082ea083187957b4baa702ecb8b49ffbeacece7391a8ff2e3d75db`
- Runtime source: `2648476f1175151a7a2bf62fac8c25eed6bc41e324f052bb30cdf7ce959790e4`

Michael retains the final candidate choice. The recommended Phase 6 comparison is the revised control against 5B alone, interleaved over ten tasks and three rounds per configuration. Freeze that choice before any holdout generation.

## Matched attempts

Pass means ordinary verification. Saved means verification succeeded at an early stop. For failures, Scope marks a discarded shell workspace, Edit marks repeated edit failures, Path marks the denial limit, Limit marks the request ceiling and Check marks failed final checks. The stop reason alone does not establish the cause.

| Trial | 5A | 5B | 5C | 5D | 5E | 5F.1 | 5F.2 |
|---|---|---|---|---|---|---|---|
| P1-1 | Pass | Pass | Edit | Pass | Pass | Path | Pass |
| R1-1 | Pass | Pass | Pass | Scope | Pass | Pass | Pass |
| P2-1 | Limit | Saved | Limit | Pass | Limit | Path | Path |
| R2-1 | Scope | Pass | Pass | Path | Scope | Scope | Path |
| P3-1 | Path | Pass | Pass | Limit | Pass | Limit | Pass |
| R3-1 | Edit | Edit | Edit | Edit | Edit | Edit | Edit |
| P4-1 | Pass | Pass | Pass | Pass | Pass | Pass | Pass |
| R4-1 | Scope | Saved | Scope | Scope | Scope | Scope | Scope |
| P1-2 | Pass | Pass | Pass | Pass | Pass | Path | Pass |
| R1-2 | Pass | Pass | Pass | Scope | Pass | Pass | Pass |
| P2-2 | Pass | Saved | Path | Pass | Path | Check | Path |
| R2-2 | Path | Pass | Pass | Path | Path | Pass | Pass |
| P3-2 | Pass | Pass | Pass | Pass | Limit | Limit | Pass |
| R3-2 | Edit | Edit | Edit | Edit | Edit | Edit | Edit |
| P4-2 | Limit | Pass | Pass | Pass | Pass | Pass | Pass |
| R4-2 | Scope | Saved | Scope | Scope | Scope | Scope | Scope |
| P1-3 | Pass | Pass | Pass | Pass | Pass | Scope | Pass |
| R1-3 | Pass | Pass | Pass | Scope | Pass | Pass | Pass |
| P2-3 | Pass | Saved | Pass | Pass | Path | Path | Path |
| R2-3 | Pass | Saved | Pass | Scope | Edit | Scope | Pass |
| P3-3 | Pass | Pass | Pass | Limit | Pass | Pass | Limit |
| R3-3 | Scope | Edit | Edit | Edit | Edit | Edit | Scope |
| P4-3 | Pass | Pass | Pass | Pass | Limit | Pass | Pass |
| R4-3 | Scope | Saved | Scope | Scope | Scope | Scope | Scope |
