# Phase 4 results · Agent Harness

**December 13, 2026 · All three measurement gates passed.** The untuned agent verified **14 of 24 attempts (58.3%)** on the Fedora workstation. It solved six of eight development tasks at least once. Three tasks passed on every attempt. P5 and R5 stayed sealed from inference.

**The main finding is a gap between producing a patch and finishing the task.** Nine of the ten stopped attempts had already produced a confirmed patch that passed a separate check after scoring. Those checks do not change the score. They identify a specific opportunity for a controlled experiment.

## Scored outcomes

| Task | Round 1 | Round 2 | Round 3 | Verified | Median seconds |
|---|---|---|---|---:|---:|
| P1 · Pagination | Pass | Pass | Pass | 3/3 | 27.16 |
| R1 · Empty slice | Pass | Pass | Pass | 3/3 | 11.51 |
| P2 · Multiline CSV | Path limit | Path limit | Path limit | 0/3 | 18.96 |
| R2 · Ownership | Pass | Scope | Pass | 2/3 | 29.58 |
| P3 · Interface migration | Pass | Request cap | Pass | 2/3 | 42.23 |
| R3 · CLI parsing | Pass | Repeated edits | Repeated edits | 1/3 | 36.65 |
| P4 · Noisy pytest logs | Pass | Pass | Pass | 3/3 | 26.48 |
| R4 · Workspace trait | Scope | Scope | Scope | 0/3 | 14.23 |

Python verified 8/12 attempts and Rust verified 6/12. The six new P1 and R1 attempts reproduced Phase 3's perfect smoke result. The other six tasks verified 8/18. The trial set is small and repeats the same prompts and seed. These numbers describe this configuration and task set.

### Why ten attempts stopped

| Cause | Count | What the evidence shows | Partial patches passing later |
|---|---:|---|---:|
| Disallowed paths | 3 | All P2 runs stopped at the third rejected request. The journal code was `denied`. | 3 |
| Discarded shell workspace | 4 | R2-2 and all R4 runs hit a snapshot policy refusal. Only earlier confirmed edits were retained. | 4 |
| Repeated edits | 2 | R3-2 and R3-3 stopped after repeated no-op edits. | 1 |
| Generation request ceiling | 1 | P3-2 reached 30 requests. | 1 |

The raw aggregate calls 14 replies malformed. All 14 rejection events were path denials, including some in successful attempts. There were no recorded malformed JSON rejections or literal edit misses. Shell command text is not present in the journal, so the exact offending path behind each discarded shell snapshot is unknown.

## Independent diagnostic after scoring

The diagnostic verified the hash of each retained patch and its last confirmed tree, applied the patch to the original clean fixture and ran the same external checks in fresh offline Podman containers. No additional model requests were made. No rejected trees were restored. The sole failing partial patch, R3-2, changed the parser to return a Result while the caller still tried to print it directly. Rust reported E0277.

**Grader limitation.** All three P2 patches enable `skipinitialspace=True`. Python's default CSV reader preserves the space in the second field of `a, b`. The candidate setting removes it. The frozen P2 cases miss that difference. A diagnostic pass establishes success on the fixed cases only. Add a whitespace-preservation case to a future fixture revision and rerun its baseline before comparisons.

## Performance

| Metric | Observation |
|---|---:|
| Scored wall time including model loads and teardown | 665.58 s (11 min 6 s) |
| Median attempt | 26.24 s |
| Slowest attempt | P3-2, 69.6 s |
| Verified attempts per wall-clock hour | 75.72 |
| Model requests | 280 |
| Prompt tokens across requests | 764,091 |
| Cached / newly evaluated tokens | 705,491 / 58,600 |
| Cached share of prompt tokens | 92.33% |
| Generated tokens | 35,945 |
| Tool time, included in wall time | 156.38 s |
| Truncated tool results | 6 |
| GPU 0 · peak used / minimum free | 14,263 / 1,645 MiB |
| GPU 1 · peak used / minimum free | 12,015 / 3,896 MiB |

GPU observations are sampled device-wide values. Cache share is the sum of cached prompt tokens divided by the sum of rendered input tokens. Throughput excludes fixture qualification and post-score diagnostics.

## Acceptance and provenance

- **M4-01 passed.** The 40 grader controls across 10 fixtures accepted the 10 references and rejected the broken, empty and scope-violating cases. The offline image includes pytest 8.4.2, Cargo 1.100.0 and rustc 1.100.0. Qualification repeated isolation, dispatch, GPU profile and noisy-log paging checks. The diagnostic was recovered on page nine of the 17,583-byte output.
- **M4-02 passed.** The new suite completed 24 distinct pairs, 12 per language, with one terminal record each. No holdout inference, substitutions, missing attempts or infrastructure errors occurred in the scored suite.
- **M4-03 passed.** All 87 automated tests passed. The audit reconciled hashes, token totals, elapsed times, GPU streams and terminal outcomes. A separate rebuild from copied evidence matched all 24 sets of attempt, request, tool and GPU records. A synthetic setup failure remained in the denominator. The synthetic suite is ineligible for promotion.

The original attempt at a suite stopped on its fourth trial, R2-1. Its journal reported an unknown outcome when the collector rejected shell output. The original run remains ineligible. The benchmark now treats a fully framed shell completion followed by a specific policy refusal and confirmed teardown as a terminal failed check. Rejected contents are discarded. Uncertain completion or cleanup still stops the suite. The new revision passed fresh qualification before restarting all 24 trials. The original Phase 3 rootfs remains separate.

| Record | Identifier |
|---|---|
| Excluded suite | `run-1797190468536699943` |
| Qualification | `qualify-1797190624307136812` |
| Scored suite | `run-1797190681037448470` |
| Separate diagnostic | `diagnostic-1797191374174404386` |
| Source SHA-256 | `c261eb66d4398755dfbdc7de55bcec25113d8f946f7742c97cbca85ff33de912` |
| Comparison profile SHA-256 | `88114043cdfca48288bb1d2850c2109b0785d945319826b1c78aac314ccdf745` |
| M4 image SHA-256 | `9bb0b92b9baf6f9aa33bfb7ef595a20e7b327bc2d9aae190f0b22850cf416b50` |

## Recommended next experiment

Keep this baseline frozen. Test independent grading of the last confirmed patch on safe early stops as a separate variant. Require confirmed teardown, no pending intent, a valid patch and time remaining within the original budget. Preserve the stop reason alongside the verification result. Exclude uncertain state and infrastructure failures. Compare the same 24 pairs with the frozen profile, and keep the holdouts sealed. Do not infer a future score from the diagnostic because it ran outside the scored deadlines.
