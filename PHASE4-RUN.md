# Phase 4 · Reproduce the untuned baseline

Run from this project's root in the trusted Fedora desktop session. The CLI uses the M3 model and llama.cpp route driver, rootless Podman, SQLite in Python, and the fixed M4 inputs in `benchmarks/v1/`. Do not load another model alongside the suite. Model commands only run in the disposable, offline Podman environment.

## Before scoring

Run the following to check the Python tests and print the development schedule. Neither command generates a scored attempt.

```bash
/usr/bin/python3 -m unittest discover -s tests -v
/usr/bin/python3 -m agent_harness phase4 plan --json
```

Keep the validated Phase 2 archive at `.m1-cache/phase2.tar`. Its digest must match the M3 parent. If restoring from source, follow the Phase 2 setup and rebuild the route driver with `bash build.sh` using the same llama.cpp revision. The M4 image builder reads the local system Cargo binary and its linked libraries. It also reads five wheel files from `.m1-cache/m4-wheels/`. No Python packages need to be installed into the host interpreter. The following preparation requires network access only when the wheels are missing.

```bash
mkdir -p .m1-cache/m4-wheels
/usr/bin/python3 -m pip --isolated download --only-binary=:all: --no-deps \
  -d .m1-cache/m4-wheels pytest==8.4.2 pluggy==1.6.0 iniconfig==2.3.0 \
  packaging==25.0 pygments==2.19.2
(cd .m1-cache/m4-wheels && sha256sum -c ../../benchmarks/v1/wheels.sha256)
```

The original GGUF, compiled driver and large root filesystems are excluded from the source archive. The M3 parent manifest is retained as provenance. Local absolute paths and file identities there refer to the original host.

## Qualify and run

```bash
nvidia-smi
/usr/bin/python3 -m agent_harness phase4 qualify --json
```

Use the returned qualification directory in the next command. Qualification builds a separate phase4.tar and checks its llm profile, isolation, M2 tool dispatch, noisy log recovery and all 40 grader controls. It does not run the model on any fixture. P5 and R5 are sealed from inference, including examples and warmup. Their definitions are available to the trusted grading code. Keep them out of future tuning prompts.

```bash
/usr/bin/python3 -m agent_harness phase4 run --qualification "$QUALIFICATION_DIR" --json
```

Use the returned suite directory for the offline checks. A fresh run always creates a new suite. Do not restart a failed attempt in place. Preserve a partial suite and resolve the blocker before rerunning. The final report remains ineligible after any infrastructure failure or unknown execution state.

```bash
/usr/bin/python3 -m agent_harness phase4 audit "$SUITE_DIR" --json
/usr/bin/python3 -m agent_harness phase4 report "$SUITE_DIR"
```

The audit checks the trace, reads the index and refreshes the report. It may recreate recovered patches from durable checkpoints. To reconstruct a lost index from complete evidence, use `phase4 audit "$SUITE_DIR" --rebuild`. This validates a temporary index before replacing the suite's SQLite file. Keep a separate copy of the original if investigating a discrepancy. Treat evidence directories as private and use only trusted local input paths.

## Reading the results

- The total denominator is 24 when complete. Each language contributes 12 trials and each development task contributes three. The two holdouts and six Phase 3 attempts contribute zero.
- Each attempt starts with the original tree and a freshly loaded driver. Reported throughput includes all model loads, verification and gaps from first start through last teardown. Test setup and qualification are excluded.
- GPU numbers are sampled device-wide usage including other applications. Peaks are observations. Time for tools includes container startup and cleanup. Do not sum those overlapping counters twice.
- The P4 check buries a diagnostic between long output streams. The R4 test script removes Cargo build artifacts in its isolated workspace before the snapshot check because Cargo creates hard links. The sandbox still rejects hard-linked files during collection.
- Code changes are reviewed through patches. Scope and test checks are limited to the pinned cases. Repeated trials on the same tasks are descriptive measurements and do not establish general coding accuracy.

## Handling rejected workspaces

The first suite, `run-1797190468536699943`, stopped after four attempts. R2-1 reached a collector rejection for unapproved or oversized shell output. Its original journal has an unresolved intent. The suite is ineligible and is retained separately. Its three verified results are excluded from later scoring.

The revised benchmark records a terminal failed check only when the shell wrapper supplies a complete exit frame, the pinned collector returns an explicit policy refusal, and the container tears down successfully. The rejected tree is discarded. This does not retry the command, advance generation or count the partial patch as a solve. Other uncertain outcomes still stop the suite. The change applies only to Phase 4. Scripts, task descriptions, reference fixes, grader expectations, model settings and resource budgets are unchanged between these runs.
