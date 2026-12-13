# Phase 1 · Sandbox and patch export

**Status — Passed on Fedora.** Host run `evidence/M1/1797150357371955092` passed M1-01 through M1-04. The baseline remains one slot at 32,768 tokens. No model calls were made.

## Verified acceptance results

| Gate | Observed result |
|---|---|
| M1-01 · Isolation | All 15 controls were true across 12 recorded container starts. No rejected mounts or visible host canaries. |
| M1-02 · Resource limits and cleanup | CPU throttling, PID, disk and log limits passed. The separate 128 MiB cgroup killed a 160 MiB test allocation. Timeout, interrupt and simulated restart cleanup passed. |
| M1-03 · Patch export | Source unchanged. Reapplying the saved sample patch in a clean directory reproduced the recorded paths, content hashes and executable flags. |
| M1-04 · Offline fixtures | Python failed with the expected boundary assertion and Rust with the expected indexing panic. Both fixed checks returned zero. Both saved patches independently reproduced the recorded files. |

Median startup including preflight was 160.5 ms. Median teardown was 105.0 ms. The separate restart recovery exercise is outside those 12 timing records.

The local filesystem archive matched the recorded SHA-256 `6d30f321a0f96df8e2a6dfee06251b0bed7dcfe5eef489958991b976827e149e`. The host reported Podman image ID `c50676de5890c1b8b5f85ef0d845228d6afafb0b9f19c875d91c3d54e0bb9025`. The next milestone is deterministic tool validation. This run covered fixed fixtures only.

## Run on the Fedora workstation

From the trusted agent_harness project directory, as the ordinary Fedora user, run the following command.

```bash
python3 -m agent_harness phase1
```

Leave llama-server running if desired. This command has no dependency on the GGUF or GPUs and preserves the M0 baseline of 32,768 tokens and one slot. It generates a fresh evidence/M1 directory, builds an offline root filesystem from the installed distribution tools, imports it into rootless Podman and runs only built-in tests. It never executes model output. Exit 0 indicates the full run passed, 1 indicates failure and 2 indicates unavailable infrastructure. Look for the final isolation.json path and the first error if a check fails. Run `python3 -m unittest discover -s tests -v` separately for the local suite.

The build targets this x86-64 Fedora machine with its system Python, Rust standard libraries, rustc, GCC, binutils and core utilities. It requires Git, Python 3.11+, rootless Podman, enforcing SELinux, seccomp, cgroup v2 delegation and a valid subordinate UID/GID mapping for the live run. Keep roughly 2 GiB of free disk for staging and import. Do not use sudo, disable labeling or enable network access to make tests pass.

## Historical local results before the host run

| Gate | Local evidence | Still required |
|---|---|---|
| M1-01 | All 15 required controls reject false and missing values. The mock runner refuses seeding after a failed check. | Real container canaries, security context, mount and network checks |
| M1-02 | Log cap, local process timeout, cleanup refusal and validation tests passed. | Real cgroup, filesystem, timeout, interruption and restart tests |
| M1-03 | A fresh Git copy reproduced edits, addition, deletion and executable-bit changes. The source stayed unchanged. Negative cases include links, FIFO, unsafe paths, staged, dirty and untracked files. | Repeat with changes produced inside the container |
| M1-04 | P1 failed on the first page boundary. R1 panicked on an empty slice. The two exported fixes passed independent checks. | Repeat both failures and both successes in fresh offline containers |

The recorded local run is in `evidence/M1/1797150016544453406/`. It includes the report, deterministic fixture commit IDs, per-file hashes, modes, sample.patch, P1.patch and R1.patch. See `evidence/M1/subscription-tests.txt` for the unit suite. The fixture repositories are temporary and recreated on every run. Only the fixed, trusted fixtures were executed directly on the host.

The two local builds produced the same rootfs SHA-256, `f03c727dec12107da6f7ac3e3800ed800cf30322bc2b834b11e00d655e4b068c`. This is the input archive hash. The Podman image ID is recorded separately after a successful import. The system Python archive loaded its packaged standard library and the unpacked Rust toolchain compiled a smoke program using the packaged sysroot. Neither check provides container isolation.

The session's Podman runtime directory was read-only. A separate empty runtime directory reached newuidmap, where writing the namespace mapping was denied. The command stopped before loading any project files into a container.

## Podman mount correction

Host run 1797150115337791087 imported the image but Podman rejected nr_inodes=4096 before startup. The corrected flags keep 64 MiB for /work and 128 MiB for /tmp. The Rust fixture needs execution in /work. The /tmp mount uses noexec. Both retain nosuid and nodev. There is no separate 4,096-inode quota. The 512-file transfer limit does not limit temporary files inside a running container. Regression tests check both memory profiles. The local retry 1797150198378780921 was blocked before launch by runtime permissions. The subsequent host run verified the corrected mounts.

## Fedora automatic mounts

Host run 1797150244122353634 passed 14 controls and failed the aggregate mount check. The original probe did not capture the failing path. The host default maps subscription data to /run/secrets. Podman's rootless subscription lookup uses HOME/.config rather than the previously supplied XDG_CONFIG_HOME alone. The runner now supplies its own empty mounts file explicitly to Podman 6.2.1 and disables generated passwd and group entries. No system settings change. The existing image supplies the non-root account. Unexpected mount destinations, the secrets path and NVIDIA devices still block seeding. The report now includes mount_issues without printing mount sources or file contents.

Updated local run 1797150320416029961 rebuilt the helper with rootfs SHA-256 `6d30f321a0f96df8e2a6dfee06251b0bed7dcfe5eef489958991b976827e149e`. Local Podman initialization remained blocked. The subsequent host run passed all four gates.

## Implementation choices

- **Input.** Select explicit tracked paths and a full commit in a clean, ordinary SHA-1 Git checkout. Use a separate Git directory for index and blob queries. No checkout hooks, repository filters or external diff helpers are needed. The first version accepts up to 512 UTF-8 files and 4 MiB of selected text, with conservative path restrictions. Review input selections for embedded credentials. The harness folder itself does not need to be a Git repository for these tests.
- **Isolation.** A fresh container receives approved text via standard input only after preflight. No checkout bind mount or host relabeling is needed. A 64 MiB private tmpfs holds the working copy, with 128 MiB for temporary files. Each invocation returns a validated tree for the next call. Excluded build artifacts and notes do not persist. A timeout discards that invocation's changes. This is a deliberate change from the shared per-run directory proposed in the plan.
- **Limits.** The normal runner uses two CPU equivalents, 1 GiB of memory with swap disabled, 64 processes and a 64 KiB combined output cap per invocation. The live suite checks CPU throttling, PID and workspace exhaustion, a bounded 160 MiB allocation inside a separate verified 128 MiB cgroup, a two-second timeout and cleanup. The expected memory kill is confined to a disposable test container. The run records startup and teardown times.
- **Cleanup.** Only containers matching the private recovery journal and expected label are eligible for removal. A process lock serializes acceptance runs. Podman also has a finite lifetime per container. The imported image is retained for inspection. No global prune is performed.
- **Output.** Treat returned JSON and generated code as untrusted. Export only approved paths. Apply patches in a second private directory and compare bytes and executable flags. The original checkout never receives an automatic patch.
- **Scope.** This is an acceptance runner for the fixture toolchain. General Cargo dependencies, pip packages, long-lived scratch files, agent dispatch and production grading are outside this run. The image builder is included in the source archive. Host binaries, weights and the generated rootfs are excluded.
