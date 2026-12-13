# Running and auditing Phase 5

Use Python 3.11+ from the project root. The source package includes the scored evidence and required archived M4 replay data. It excludes the GGUF, built route binary, image archives, wheels and other dependencies. See PHASE4-RUN.md for the Fedora build and dependency steps. Treat evidence as private because it contains task snapshots, model responses and traces.

## Audit without GPUs

Use a copy of the project with the same source, tests, schedule and versioned fixtures. The audit reconstructs SQLite in disposable directories and leaves the scored records untouched.

```bash
/usr/bin/python3 -m unittest discover -s tests
/usr/bin/python3 audit_phase5.py evidence/M5/run-1797192848920572560
/usr/bin/python3 -m agent_harness phase5 audit --suite evidence/M5/run-1797192848920572560/5B
```

Each stage has a report, a SQLite index, diagnostics and per-attempt journals. Each candidate also has comparison.json with gained and lost pairs. The shared decisions.json records recommendations. The independent audit orders records by their identifiers because insertion order may differ after rebuilding.

## Fresh campaign on the workstation

Stop other GPU model servers. Use rootless Podman, both GPUs and the validated Phase 4 image inputs. Run the following as the desktop user.

```bash
mkdir -p -m 700 .m1-cache/phase5-temp
export TMPDIR="$PWD/.m1-cache/phase5-temp"
/usr/bin/python3 -m agent_harness phase5 plan
/usr/bin/python3 -m agent_harness phase5 qualify
```

Set QUALIFICATION_DIR to the newly printed directory. Confirm the stress evidence exists and qualification ended successfully.

```bash
/usr/bin/python3 -m agent_harness phase5 run --qualification "$QUALIFICATION_DIR"
```

The run is serial. It may use both GPUs for over 90 minutes. Tests and qualification precede the 24-pair control. Each intervention starts from the same baseline and a fresh slot. The optional reminder arm runs only if the revised control supports testing it. Under Phase 5 the versioned P2, R3 and R4 files override their v1 equivalents. The other tasks are unchanged.

Leave incomplete suites in place. A fresh run starts from control. For a later-stage interruption, the optional --previous argument accepts a previous campaign directory with matching source, design, qualification and test assets. It copies fully audited suites and reruns incomplete suites from their first pair. Never use it after changing the scoring configuration. No candidate is enabled in the ordinary run command.
