# Phase 5 decision matrix

**Test safe-stop verification first, then workspace guidance.** The first asks whether a good patch can still be verified when generation stops. The second asks whether the agent can avoid the stop altogether. Score them separately because both address some of the same attempts.

## Decision before experimentation

Correct the CSV grader, separate denied paths from malformed calls, and rerun the 24-pair control. These are prerequisites for trustworthy comparison. Preserve the official 14/24 Phase 4 result. The first decision point is 48 new attempts including the control. Testing the second intervention brings the total to 72.

## Priority on the measured workload

| Rank | Intervention | Impact ↑ | Cost ↓ | Risk ↓ | Evidence ↑ | Score / 100 | Action |
|---:|---|---:|---:|---:|---:|---:|---|
| 1 | Verify on safe stops | 5 | 3 | 3 | 4 | 77.50 | Test first |
| 2 | Explain workspace rules | 4 | 2 | 2 | 3 | 67.50 | Test second |
| 3 | Run public checks after edits | 3 | 4 | 3 | 3 | 46.25 | Target Rust |
| 4 | Remind the agent to finish | 2 | 1 | 3 | 2 | 40.00 | Optional pilot |
| 5 | Keep working notes | 1 | 3 | 3 | 1 | 15.00 | Defer live priority |
| 6 | Rebuild context | 1 | 5 | 4 | 1 | 3.75 | Stress test first |

**Scoring assumptions.** The ratings and weights are engineering judgments. The score ranks experiments and does not estimate success probability. Each rating runs from 1 to 5. Impact measures plausible improvement to verified outcomes or throughput on the eight development tasks. Cost combines implementation, testing and recurring runtime. Risk covers correctness, isolation and lost solves. Evidence measures support for the intervention itself.

| Criterion | Weight | 1 | 3 | 5 |
|---|---:|---|---|---|
| Expected impact | 40% | No measured trigger or demonstrated need | Material benefit on one task | Broad recovery potential across several tasks |
| Cost | 15% | Small prompt or counter change | Stateful integration and tests | Complex infrastructure and ongoing overhead |
| Risk | 15% | Negligible behavioral change | Could misgrade or lose solves without guards | Major unresolved safety or integrity exposure |
| Evidence strength | 30% | No observed benefit mechanism | Direct failure evidence, remedy untested | Repeated controlled live improvement |

Intermediate ratings fall between these anchors. Evidence 4 indicates direct patch-level confirmation outside the scoring deadline. No intervention has controlled live evidence yet. A high risk score can never override a failed safety gate.

`Priority = [40 × (impact − 1) + 30 × (evidence − 1) + 15 × (5 − cost) + 15 × (5 − risk)] / 4`

## Why each intervention ranks here

### 1. Verify on safe stops

Nine of ten retained patches passed later, spanning five tasks. Six passes remain across four tasks after setting P2 aside. Three stopped patches exactly matched official wins.

Reuse the grader under the existing deadline. Incorrect handling of a pending call or teardown could credit an unsafe state.

**Experiment.** Grade only the last durable patch after confirmed cleanup. Require matching hashes and time remaining. Keep the original stop reason.

### 2. Explain workspace rules

Seven stops involved scope. P2 had three path-limit stops. R2 and R4 had four discarded shell snapshots. The exact offending shell artifacts are unknown.

A short public manifest is inexpensive. Extra prompt text may distract the model, and guidance cannot fix every collector refusal.

**Experiment.** Compare denials, discarded snapshots and normal completions. Keep permissions and retry limits fixed.

### 3. Run public checks after edits

R3-2 changed the parser return type without updating its caller. It was the only retained patch that failed the later checks. R3-3 already had a passing patch.

Compiler feedback can expose a real error. Extra builds consume time, and poor isolation could let a check change the tree.

**Experiment.** Use approved public checks on disposable copies. Require detection of the caller mismatch and measure net throughput.

### 4. Remind the agent to finish

P3-2 spent 41.4 seconds after its last tree change. Six successful trials would also have received the proposed hint.

The hint is cheap. It could interrupt useful verification or encourage a premature final answer.

**Experiment.** Replay successful cases first. Track lost wins and requests after the last change. Never force a stop.

### 5. Keep working notes

No stopped attempt established lost task state. Repeated edits alone cannot establish that notes would help.

A private scratchpad needs path checks and cleanup. Stale notes could mislead later actions.

**Experiment.** Require a long-task stress case showing actual reuse. Exclude notes from patches, verdicts and subsequent runs.

### 6. Rebuild context

The largest prompt used 8,760 of 32,768 tokens. None of 280 requests reached the planned 70% trigger. No context-limit stop occurred.

Rebuilding requires deterministic replay and pair preservation. A bad rebuild could drop constraints or invalidate the cached prefix.

**Experiment.** Force two rebuilds on a long trace. Require preserved constraints and call IDs, then measure prefill cost separately.


## Sensitivity and overlap

- **CSV uncertainty.** All three P2 patches share one hash and strip leading spaces after delimiters. Excluding those cases leaves six later passes across R2, R4, P3 and R3. As a stress test, dropping safe-stop impact by one point gives 67.50, tied with workspace guidance. This is a hypothetical downgrade. The stronger grader has yet to be run.
- **Cost-first alternative.** At 25% impact, 35% cost, 20% risk and 20% evidence, workspace guidance scores 70.00 versus 67.50 for safe-stop verification. Choose guidance first if engineering capacity is the binding constraint.
- **Do not add recoveries.** All seven scope-related stops are also in the nine later passes. The seven represent three task types. Neither the seven nor the nine establishes incremental live solves. Of 24 attempts there were only nine distinct patch hashes.
- **Reminder exposure.** I replayed a counter starting at the first changed tree, resetting at each change and counting completed tool outcomes on an unchanged tree. Rejected requests do not count. Six successes and four stopped runs reached six. R3-2 reached the threshold on its terminal no-op, leaving no next turn. The other stopped cases were P3-2, R2-2 and R3-3. No causal effect can be inferred from this replay.
- **Long tasks.** Notes rank above rebuilding on estimated cost and risk alone. Both have weak support on these tasks. Keep the original stress tests and rerank them if real workloads approach context capacity.

## Adoption gate

Use one flag at a time against the revised control with identical budgets and matched task/trial keys. Require zero safety regressions, no loss of two or more solves on any task, and no decline in verified solves per wall-clock hour. Require more verified solves or an equal count with at least 10% lower median time across all attempts. Keep inconclusive flags off. Keep P5 and R5 sealed until Phase 6.

## Evidence

The ten stopped trials come from `Phase5-Failure-Evidence.csv`. I matched each patch hash and later verdict to `evidence/M4/diagnostic-1797191374174404386/partial.json` and the exported patches under `evidence/M4/run-1797190681037448470/`. The same suite’s SQLite requests and per-attempt journals supply prompt counts and reminder exposure. `PHASE5.md` defines the six proposed interventions and release rules. No new model runs were used.
