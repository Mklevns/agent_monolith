# Phase 6 · v1 candidate and validation protocol

> **Historical, retired 2026-12-14.** Phase 6 ran on an earlier sandbox image and its schedule can no longer be launched. The image was requalified on 2026-12-14 with same-code controls and the gate was accepted. New evaluation runs use `agent-harness eval` (see `agent_harness/benchmarks/evals.py`). The text below is kept as the record of how the campaign was run.

**Planning status** · The proposed candidate is 5B alone. No holdout generation, release decision or production change has occurred. This protocol skips the optional tuning work described in the roadmap. Michael owns release selection. Codex owns runner implementation, evidence and audit.

## Scope

Compare fresh corrected 5A against the same configuration with only `verify_on_stop` enabled. Keep workspace guidance, automatic checks, finish reminders, notes and rebuilding off. Carry forward the P2, R3 and R4 fixture corrections. Defer R3 caller diagnostics and all parameter sweeps. R3 scored 0/21 across arms. E0277 was confirmed for all three 5B failures. Record the other cases by observed stop reason.

Use the Phase 5 single-slot 32,768-token profile, temperature 0, seed 42, up to 30 requests and 1,200 seconds per attempt, including grading. Keep the existing safe-stop eligibility, checkpoint validation, deadlines and independent checks intact. Never promote uncertain work.

## M6-01 · Before scoring

1. Implement a separate Phase 6 runner. Preserve the Phase 5 holdout guard. Test duplicate, missing and reordered keys, flag drift, invalid snapshots, interrupted writes and cleanup failures with synthetic data.
2. Require a private project temporary directory with owner-only access for every trial. Check Git initialization, available space and cleanup before scoring. The earlier exit 128 remains unexplained.
3. Requalify the frozen runtime and grade controls. Verify parity with the reference settings. Document and requalify any packaging or instrumentation differences before the first model call. Record a reproducible source revision before running. Use the dedicated phase6-release Git checkout. The parent project’s Git directory is read-only. Commit the complete runner, scorer, tests, guide and pinned schedule before qualification. A planning commit cannot serve as a launch freeze. From the clean checkout run `python3 preflight6.py` and save the returned provenance in the external launch manifest. Require the same commit, tree, archive hash and clean working tree before every attempt and at release. Tag that SHA only after M6-03.
4. Persist a read-only launch manifest with exact source, arm configuration, schedule, model, template, image, fixtures, grader and executable hashes, server arguments and environment. Recheck before each launch. Block any mismatch. The schedule contains reference configuration digests only. Compute these as SHA-256 of compact sorted JSON for reference_settings merged with the arm's feature field. Hash the actual runtime separately.

Schedule file SHA-256 · `301e8c354dfff423b7246504d59b1c513a7250ecaa12a4a0d0b9ed693ad6662b` (host pins recorded 2026-12-14 from requalify on 6b5b540; see "Host pins" below)

## M6-01 · Scoring

Run Phase6-Trial-Schedule.json in order. Start a fresh server and workspace for each attempt. Keep each task-round pair adjacent. Each arm leads 15 pairs, including three of the six holdout pairs. Reverse the lead for a given task each round. This reduces order bias. Never select a better retry. Journal infrastructure failures and keep them in the denominator. Before any work, durably append a start record. Append finish only after evidence, independent outcome and teardown are durable. Bind each event to the manifest digest.

- A graceful pause request lets the active attempt finish under its original deadline, then stops before the next start. Resume only the next unstarted key after verifying the identical manifest and complete ordered prefix.
- On recovery, any unmatched start is interrupted. Preserve it and invalidate the entire suite. Never retry, replace or skip that key. A torn journal, duplicate, reordered event or missing evidence also blocks adoption. If holdouts were exposed, retire them for future blind comparisons.
- An infrastructure outcome with a durable finish counts as an unsuccessful attempt. It cannot erase a safety or evidence failure.

Audit 60 unique outcomes. Report 24 development and six holdout attempts per arm, P5 and R5 individually, and totals out of 30 per arm. Report paired gains and losses, per-task changes, verified solves per hour using each arm's summed wall time including setup and cleanup, all-attempt median latency, safety events and infrastructure failures. Use journal rejection codes to separate denied paths, unsafe paths and malformed calls. Reconcile independent verdicts with SQLite.

## M6-02 · Decision

**Additional holdout veto, fixed before exposure.** Require 5B to match or exceed 5A on combined P5 and R5 solves out of six. A 4/6 candidate against a 6/6 control fails even if it wins overall. A tie clears only this veto.

Retain 5A for incomplete evidence, any unresolved infrastructure failure in either arm, any safety regression, any task losing at least two solves out of three, or lower throughput. Otherwise select 5B only for more verified solves overall or equal solves with at least 10% lower median elapsed time. Retain 5A in all other cases. Never tune on revealed P5 or R5. Replace exposed tasks before another blind evaluation. Six held-out attempts per arm offer limited evidence about other repositories.

## M6-03 · Release

Install the selected revision from the quickstart on a clean matching Fedora host. Require doctor, M1 boundaries, M2 tools, M3 stop cases, the M3-04 smoke gate and applicable M5 replay tests to pass. Run exactly three P1 and three R1 attempts under the selected profile. Require six complete records and at least one independently verified exported patch on each task. Report every result, flag any drop from 6/6 and forbid selective retries. Requalify a changed revision before release. Compare source and container inventories before and after. Require zero source changes and zero leaked containers. Block release if any gate fails. Tag only the exact tested commit. Publish the pinned manifest, benchmark report and failure examples alongside the tag as external release assets. Keep generated artifacts outside the checkout so publication cannot change the tested SHA. Include a cleanup guide and limitations covering the single slot, R3, disabled features and observed variance at temperature zero.


## Offline checks and runner integration

Run `python3 -m unittest discover -s tests` in the committed checkout. Use `python3 preflight6.py --manifest /absolute/path/to/manifest.json` for offline checks. Keep the manifest outside the checkout. Include provenance, settings equal to reference_settings, arms, runtime_sha256, executable_sha256, qualification_sha256 and environment_sha256. The offline checker validates provenance, pinned settings and digest format. The runner must independently recompute live hashes and verify qualification before enabling inference.

Phase 5 metrics assumes a single-arm development schedule and a unique tag. Its paired audit expects stage metadata. Leave both untouched. The Phase 6 ordering index uses (arm, pair) as the primary key and maps order to sequence. Join opposite arms on pair and check holdout parity. Store attempts under separate arm/pair directories. Normalize verified, failed and infrastructure outcomes into the index while preserving detailed event codes. The index alone cannot establish independent grading, cleanup, safety or full database parity.

## Host commands

Run from the dedicated checkout. Install the pinned routes binary at ./routes and the pinned GGUF in the parent directory. Prepare .m1-cache as in the Phase 5 guide. Use the same environment throughout.

```bash
python3 -m unittest discover -s tests
python3 preflight6.py
python3 run6.py freeze ../evidence/M6/campaign
python3 preflight6.py --manifest ../evidence/M6/campaign/launch.json
python3 run6.py run ../evidence/M6/campaign --pin "$FROZEN_SHA256"
python3 run6.py audit ../evidence/M6/campaign --pin "$FROZEN_SHA256"
```

Use the SHA-256 printed by freeze for FROZEN_SHA256. The freeze step runs tests, isolation, a GPU prompt count and all 40 fixture controls. Place PAUSE in the campaign directory to stop at a boundary. Remove that marker before resuming with the identical run command. An unmatched start invalidates the campaign. Run audit after any crash to reconstruct the interrupted row. A positive numeric result is pending independent safety review. No automatic release or tag is performed.

## Host pins

**Requalified runtime, 2026-12-13.** Since the parent run, `routes.cpp`, the base rootfs pin and the grader sources have all changed. As step 3 above requires, the schedule now records the original parent values under `superseded_host_values` and leaves `rootfs_sha256`, `driver_sha256` and `grader` pending. Every other reference setting is unchanged. `freeze`, `run` and `audit` refuse a pending schedule. The strict profile still checks every other value against the parent baseline. Only `driver_sha256` is exempt, because the schedule now pins it.

**Pinned, 2026-12-14.** `run6.py requalify` on the Fedora host, at commit 6b5b540, recorded `rootfs_sha256` 887cf98c…1b66, `driver_sha256` 415f7455…7f46 and `grader` df945ad1…b3df. The schedule now reads `pinned`. Step 3 below is the remaining check before M6-01.

1. From the clean phase6-release checkout, after `bash build.sh`, run `python3 -B run6.py requalify /abs/evidence/p6-requal`. This makes no model calls. It builds the benchmark image, checks the strict profile and writes `host_pins.json`.
2. Run `python3 -B preflight6.py --write --host-pins /abs/evidence/p6-requal/host_pins.json`. Set `PIN` in `agent_harness/benchmarks/preflight6.py` and the schedule hash above to the value it prints, then commit. Phase 7 builds on this schedule, so run `python3 -B preflight7.py --write --host-pins /abs/evidence/p7-requal/host_pins.json` (or omit `--host-pins` to keep Phase 7 pending) afterwards and update its `PIN` as well.
3. Run `requalify` again from the committed checkout. With a pinned schedule it fails on any mismatch. Then continue with M6-01 as written.

