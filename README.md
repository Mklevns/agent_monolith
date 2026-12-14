# Agent Monolith

`agent-harness` is a local coding agent that produces a reviewable Git patch from a clean checkout. Python controls the session, tracks confirmed snapshots and checks the exported patch. The run leaves the source checkout untouched. Applying a reviewed patch is a separate command.

Normal runs start a local `routes` driver linked to llama.cpp server handlers. It communicates over stdin and stdout and uses one inference slot. Only the optional `live` diagnostic connects to an existing HTTP server at `127.0.0.1:8080`.

## Install from source

Use the public main branch. Run the build and benchmark commands from the harness root. For a non-editable install, use `python3 -m pip install .`. The Python package includes the campaign modules and smoke fixtures. The driver, historical fixture archives and model weights are separate.

```bash
git clone --branch main https://github.com/Mklevns/agent_monolith.git
cd agent_monolith
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e .
agent-harness --help
python3 -m unittest discover -s tests
```

Python 3.11 or later is required. You can also use `python3 -m agent_harness` in place of `agent-harness`. The scripted tests and the two planning commands work without model weights.

```bash
agent-harness phase4 plan
agent-harness phase5 plan
```

## Runtime and development

The installed `agent-harness` command and `python3 -m agent_harness` both call `agent_harness.cli.main`. The production commands load the runtime without importing the campaign package.

| Module | Responsibility |
|---|---|
| `cli`, `runtime` | Parse production commands, qualify the selected model, run an attempt and recover saved work |
| `agent`, `tools`, `sandbox`, `journal` | Control the agent loop, validate tool requests, run isolated commands and record confirmed snapshots |
| `common`, `schema`, `prompt` | Share evidence encoding, hashes, validation, tool contracts and chat framing |
| `benchmarks` | Run diagnostics, pinned suites, experiments and release audits |

Python callers of historical modules should use the new package paths, for example `from agent_harness.benchmarks import phase3`. The original top-level scripts `audit_phase5.py`, `preflight6.py` and `run6.py` still launch their campaign commands. For replay from another archive location, set `AGENT_HARNESS_M4_RUN` to the run directory and `AGENT_HARNESS_M4_DIAGNOSTIC` to the diagnostic JSON file.

Install development tools in the virtual environment and run these checks from the repository root.

```bash
python3 -m pip install -e '.[dev]'
ruff check
ruff format --check
python3 -m mypy
python3 -m agent_harness phase3 --self-test
```

The image builder copies `inside.py` and `tool_helper.py` byte for byte. Ruff formatting skips those two files and mypy uses limited checks for them to preserve the pinned image. Changes to either helper require rebuilding and requalifying the sandbox.

## Prepare the benchmark host

The strict benchmark profile checks for two visible NVIDIA GPUs with at least 13,200 MiB free each, the pinned GGUF and a matching sandbox image. The reference host runs Fedora 45 with rootless Podman, enforcing SELinux, seccomp and cgroups v2. The offline image builder uses the host Python, Rust and GCC toolchains and discovers their library paths.

Set `LLAMA_ROOT` to a CUDA-enabled llama.cpp checkout at `e985837fb173deda811150be0f003d585c950504` with shared libraries in `build/bin`. Set `MODEL` to the GGUF matching the SHA-256 in `agent_harness/benchmarks/pins.py`. Leave both GPUs free.

```bash
umask 077
export TMPDIR="$(mktemp -d "$PWD/.m1-cache-tmp.XXXXXXXX")"
export LLAMA_ROOT="$HOME/llama.cpp"
export MODEL="/absolute/path/to/model.gguf"
bash build.sh
agent-harness doctor --model "$MODEL"
agent-harness phase1
agent-harness phase2 --model "$MODEL"
agent-harness phase3 --self-test
```

`doctor` records host, model and GPU diagnostics. Phase 1 exercises sandbox isolation. Phase 2 rebuilds the cached image and tests the tool protocol. Rerun it after helper changes. The Phase 3 self-test runs scripted checks only. For the live fixture suite, use `agent-harness phase3 --model "$MODEL"`. Historical campaign qualification requires additional private assets described in [PUBLIC-SOURCE.md](PUBLIC-SOURCE.md).

## Run a task

Production `run` works from a trusted writable directory outside the target checkout. It stores the image cache in `.m1-cache` and run evidence in `evidence/M3` there. It still requires rootless Podman, enforcing SELinux, seccomp, cgroups v2, and a compatible single-slot backend with the requested context. Without a rootfs pin, production checks the cached archive against the installed helpers and rebuilds it when either helper changes. The first check can read the tar directly. Later checks use the archive and helper hashes in `.m1-cache/phase2.helpers.json`. A rootfs pin or strict benchmark run rejects a mismatched cached image without replacing it. Rerun Phase 2 after system package updates or to requalify a changed helper.

| Production option | Behavior |
|---|---|
| `--routes PATH` | Select a trusted local executable outside the target checkout. Defaults to `./routes`. |
| `--gpus 0` or `--gpus 0,1` | Set CUDA visibility for the driver. Multiple selected devices get an equal layer split. Omit to inherit visibility and use driver defaults. |
| `--sandbox-file-ops` | Run edits and writes in Podman. Unpinned runs apply validated edits in memory by default. Pinned runs and benchmarks keep sandboxed writes. Shell commands and verification always use fresh containers. |
| `--pins PATH` | Require an exact match for each supplied field in a nonempty JSON object. Omit to record observed values without enforcing benchmark pins. |
| `--no-thinking` | For thinking models such as Nemotron. Sends `enable_thinking=false` to the chat template and drops any `reasoning_content` from replies, logging its length as `reasoning_dropped`. Off by default; default requests are unchanged. |

The private state directory caches up to 32 model hashes by resolved path and file metadata and 16 local image IDs by archive digest. Supply a model SHA-256 pin to force a full read and comparison on every run. Strict benchmarks always rehash the model.

Pin files accept lowercase SHA-256 hex strings for `rootfs_sha256`, `model_sha256`, `template_sha256`, `schema_sha256` and `driver_sha256`, a `build` string and a positive integer `empty_tokens`. For example, `{"build":"b13237-e985837fb","empty_tokens":734}` pins only the build and prompt overhead. Check the attempt manifest for observed values. Benchmark commands retain their own fixed pins and dual-GPU checks.

Choose a separate, clean SHA-1 Git checkout with a regular `.git` directory and no untracked files. This example assumes the checkout contains `pagination.py` and a standard-library unittest module named `test_pagination.py`.

```bash
REPO="/absolute/path/to/clean/repo"
agent-harness run \
  --routes "$PWD/routes" \
  --model "$MODEL" \
  --repo "$REPO" \
  --commit HEAD \
  --file pagination.py \
  --read-only test_pagination.py \
  --task "Fix the off-by-one boundary error in pagination.py" \
  --check "python3 -B -m unittest test_pagination" \
  --json
```

Select at least one existing input. Use the default HEAD or supply its full 40-character lowercase SHA. Repeat these options for each relative path. Include all source and test dependencies the check needs.

| Option | Access |
|---|---|
| `--file` | Tracked input the agent can edit |
| `--read-only` | Tracked input protected from changes |
| `--create` | Optional new file the agent may create |

The host exports the patch, reapplies it to a fresh copy and runs the operator's `--check` in a new sandbox. Without a check the result can be `unverified`. The production `verify_on_stop` feature can check the last confirmed patch after an eligible early stop if enough time remains. Inspect the patch before applying it.

## Results and recovery

`--json` prints the result including the evidence directory. The following exit codes apply to run outcomes. Argument parsing errors also use exit code 2.

| Exit | Status |
|---:|---|
| 0 | `verified` |
| 1 | `failed_checks` |
| 2 | `unverified` |
| 3 | `budget_exhausted` |
| 4 | `stalled` |
| 5 | `context_limit` |
| 6 | `unknown_execution_state` |
| 7 | `infrastructure_error` |
| 130 | `interrupted` |

Pass the attempt directory containing `manifest.json` and `events.jsonl` to recover the last confirmed snapshot. Recovery writes `recovered.patch` when changes exist. It never reruns a tool.

```bash
RUN_ID="replace-with-run-id"
agent-harness recover "evidence/M3/$RUN_ID/attempt" --json
```

Keep evidence private. It can contain source snapshots, patches, task descriptions and excerpts of verification output. Raw tool logs live in session memory.

## Tools and isolation

By default the agent has 30 model requests and a 1,200-second deadline. Tool results are bounded by 4,000 characters and 1,200 tokens. Each sandbox invocation gets a fresh workspace with no network or host checkout mount, a read-only root filesystem and limits on processes, CPU, memory and storage.

| Tool | Behavior |
|---|---|
| `read_file` | Pages through text or a retained session log. |
| `edit_file` | Replaces exactly one literal match, preserving untouched bytes and mode. |
| `write_file` | Creates a new approved UTF-8 file exclusively. |
| `bash` | Runs a non-interactive shell with a 60-second default and 600-second maximum, subject to the remaining deadline. |

Shell changes can survive a nonzero exit if the snapshot passes validation. Timeouts and rejected snapshots leave the last confirmed tree intact. A verification child timeout or failing command counts as a failed check unless the overall budget expires.

## Inspect managed containers

The runner records the container name before launch and removes the container on teardown. On acquiring its lock it checks the marker and scans for managed containers belonging to the same state directory. To inspect containers across checkouts, run

```bash
podman ps -a --filter label=io.agent-harness.phase1=managed
```

Avoid system-wide cleanup. An older container without a state label needs its original marker or manual inspection.

## Historical v1.0.0 benchmark results

Evaluated offline on Fedora 45 using `Qwen3-Coder-30B-A3B` (`Q5_K_M`, 32,768-token single-slot context, `temperature=0`, `seed=42`, 30-request / 1,200-second ceiling) across 10 Python and Rust tasks (8 development + 2 held-out tasks × 3 interleaved rounds per arm = 60 trials):

| Metric | Control (Baseline) | Candidate (`verify_on_stop`) | Delta |
|---|---:|---:|---:|
| **Total Verified Solves** | 19 / 30 (63.3%) | **25 / 30 (83.3%)** | **+20.0 pts** (+6 / -0) |
| **Development Tasks (P1–P4, R1–R4)** | 16 / 24 (66.7%) | **21 / 24 (87.5%)** | +5 solves |
| **Held-Out Tasks (P5, R5)** | 3 / 6 (50.0%) | **4 / 6 (66.7%)** | +1 solve |
| **Verified Solves / Hour** | 70.23 | **93.03** | **+32.5%** |
| **Median Elapsed Time** | 26.04 s | 26.80 s | +0.76 s |
| **Infrastructure Failures** | 0 | 0 | — |

### Per-Task Breakdown (3 Trials Each)

| Language | Task | Control | v1.0.0 (`verify_on_stop`) |
|---|---|---:|---:|
| **Python** | P1 · Pagination boundary | 3/3 | **3/3** |
| **Python** | P2 · Quoted multiline CSV parsing | 1/3 | **3/3** |
| **Python** | P3 · Cross-module interface migration | 3/3 | **3/3** |
| **Python** | P4 · Noisy pytest failure diagnosis | 3/3 | **3/3** |
| **Python** | P5 · Streaming transform *(Holdout)* | 3/3 | **3/3** |
| **Rust** | R1 · Empty-slice panic | 3/3 | **3/3** |
| **Rust** | R2 · Ownership error (preserve public API) | 3/3 | **3/3** |
| **Rust** | R3 · CLI parse error propagation | 0/3 | **0/3** |
| **Rust** | R4 · Multi-crate trait implementation | 0/3 | **3/3** |
| **Rust** | R5 · Streaming Unicode boundary *(Holdout)* | 0/3 | **1/3** |

---

## Known Limitations (v1.0.0)

* **Single-slot execution:** Built for one active session per driver slot at a 32,768-token context window.
* **Cross-file Rust signature propagation (`R3`):** When updating a function signature to return `Result`, the agent frequently stalls on compiler mismatches (`E0277`) in downstream callers without targeted post-edit diagnostics.
* **Streaming Unicode boundaries (`R5`):** Multi-byte UTF-8 boundary handling in streaming Rust parsers succeeded in 1/3 holdout trials.
* **Disabled optional features:** Workspace scope guidance, automatic post-edit hooks, completion reminders, working scratchpad notes, and mid-run context rebuilding were evaluated in Phase 5 and left **disabled** in v1.0.0 because they either regressed solve rates or never activated within the 32K window.
* **Run-to-run variance at `temperature=0`:** Minor non-determinism in `llama.cpp` GPU execution still produces occasional variance across identical seeds (`seed=42`).
* **Kernel trust boundary:** Rootless Podman containers share the host kernel; use a disposable VM if running untrusted or hostile repositories.

### Selecting inputs and applying reviewed patches

The default commit is HEAD. The manifest records its full SHA. Repeat `--dir src` or `--glob 'tests/*.py'` for editable tracked files and use `--read-only-dir` or `--read-only-glob` for protected inputs. Patterns use case-sensitive fnmatch, so `*` also matches slashes. Excluded paths are skipped. Empty selections, overlapping roles and more than 512 destinations fail.

Use `recover --no-write` to audit an archive. Only apply trusted, reviewed evidence to a clean checkout at the original commit. The check leaves the checkout untouched. Applying changes the working tree without staging. Only an explicit `--allow-unverified` permits a completed unverified run.

```sh
agent-harness recover "$ATTEMPT" --no-write
agent-harness apply "$ATTEMPT" --repo "$REPO" --check
agent-harness apply "$ATTEMPT" --repo "$REPO"
```

Use `agent-harness rebuild-image [--state-dir DIR] [--json]` after host toolchain upgrades, or add `--rebuild-image` to a run. A mismatched rootfs pin leaves the previous archive intact. Progress goes to stderr on terminals. Override with `--verbose` or `--quiet`. Only use `--share-check` with a check command safe to reveal to the model. Independent verification still runs separately.

Production budgets default to `--ctx 32768 --max-requests 30 --timeout 1200 --max-tokens 2048 --threads 8`. Run `agent-harness run --help` for ranges. The context must accommodate generation, tool results and framing. Strict suites retain their fixed budgets.

### Warm inference

Use `--endpoint http://127.0.0.1:8080` for a trusted, already running single-slot llama-server with the chat input-token route and a context at least as large as `--ctx`. This sends selected content and prompts to that process. The harness checks health, slot count, context, template and token counts. It leaves the server running and cannot guarantee a fresh KV cache. Optional `--model` checks only the reported filename. File-based driver and model pins are rejected. Use the process driver when those pins are required. Set GPU selection and threads on the server itself. No proxy or redirect is used.
