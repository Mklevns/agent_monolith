# Phase 7 · run guide

> **Historical, retired 2026-12-14.** Phase 7 ran on an earlier sandbox image and its schedule can no longer be launched. The image was requalified on 2026-12-14 with same-code controls and the gate was accepted. New evaluation runs use `agent-harness eval` (see `agent_harness/benchmarks/evals.py`). The text below is kept as the record of how the campaign was run.

The decision rules are in [PHASE7.md](PHASE7.md), and they are locked. This page covers only the steps to run the campaign.

## Host pins

Phase 7 keeps every model, prompt, decoding and budget setting from the Phase 6 reference profile. The schedule owns three values that are built on the host, and checks them itself:

| Key | Source |
|---|---|
| `rootfs_sha256` | The benchmark image (`.m1-cache/phase4.tar`), built from the pinned base rootfs |
| `driver_sha256` | The `routes` binary built by `build.sh` from the current `routes.cpp` |
| `grader` | `qualification.identity()` of the current source |

Until requalify reports them, these values stay `pending` (null). They were pinned on 2026-12-14 from a requalify of commit 6b5b540, with the same values as Phase 6. `freeze`, `run` and `audit` refuse a pending schedule. The strict profile still checks every other setting against the parent baseline. Only `driver_sha256` is exempt, because the schedule pins it.

## Steps

Run everything from a clean checkout on the qualified host. Keep evidence directories outside the checkout.

1. Build the driver and image as usual (`bash build.sh`, then `agent-harness phase2 --model "$MODEL"` if helpers changed).
2. `python3 -B run7.py requalify /abs/evidence/p7-requal`. This makes no model calls. It builds the benchmark image, checks the strict profile, runs the code-mode bridge checks under real Podman and SELinux, and runs the grader controls for S1, S2, L1 and A1. It then writes `host_pins.json`.
3. `python3 -B preflight7.py --write --host-pins /abs/evidence/p7-requal/host_pins.json`. Then set `PIN` in `agent_harness/benchmarks/preflight7.py` to the hash it prints, and commit both files. The schedule now reads `pinned`.
4. From the clean, committed checkout, run `python3 -B run7.py requalify /abs/evidence/p7-check` again. With a pinned schedule, it fails if any observed value differs from the pins.
5. Run `python3 -B run7.py freeze /abs/evidence/p7`, then `python3 -B run7.py run /abs/evidence/p7 --pin <launch.json hash>` (32 attempts, about 10 hours on one worker). Pause by touching `PAUSE` or sending SIGINT, and resume by running the same command again.
6. Run `python3 -B run7.py audit /abs/evidence/p7 --pin <hash>` to rebuild the index and write `report.json`, which holds the per-shape verdicts, the error-rate flags and the offline hybrid gate.

Any change to the source after step 3 changes `grader`. Repeat steps 2 to 4 before you freeze.
