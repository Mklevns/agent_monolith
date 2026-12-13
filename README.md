# agent_monolith

> A minimalist, single-process local coding agent harness with per-call rootless Podman isolation, hard resource bounds, and independent patch verification.

**agent_monolith** is a Python CLI harness designed to run local coding models offline against a pinned `llama.cpp` server (`llama-server`). Rather than relying on multi-agent orchestration, MCP servers, arbitrary plugins, or remote fallbacks, it uses a single-process loop, a single server slot, and four tightly constrained tools to produce reviewable diffs, independent verification evidence, and honest terminal exit statuses within strict resource budgets.

---

## Design Philosophy

* **Single-loop minimalism:** One Python 3.11+ CLI, one local inference slot, four tools, and zero subagents, recursive summarizers, or runtime plugin loading.
* **Per-invocation rootless isolation:** Every tool call executes inside a fresh, zero-network, rootless Podman container with SELinux enforcement, read-only rootfs, dropped capabilities, and strict CPU, memory, process, disk, and wall-time caps.
* **Trusted host boundary:** The host owns the CLI, budgets, event journal, diff exporter, and independent grader. Containers never mount the source checkout, user home directory, sockets, or GPUs.
* **Independent verification & safe-stop recovery (`verify_on_stop`):** Neither model claims nor inline lint hooks mark a run verified. After container teardown, the host exports a bounded diff and independently grades the last confirmed checkpoint in a fresh isolated copy—recovering valid fixes even when a run hits a hard stop or discards a polluted shell workspace.
* **Prefix-preserving context:** The system prompt, tool schemas, and task description are frozen at startup, keeping request prefixes stable for KV-cache reuse while bounding every tool output to 4,000 characters and 1,200 tokens.

---

## Architecture & Four-Tool Contract

All file operations use relative paths, directory-relative `O_NOFOLLOW` traversal, and atomic same-directory replacements. Symlinks, special files, binary mutations, and parent-directory traversal are rejected.

| Tool | Behavior & Constraints |
|---|---|
| `read_file(path, start?, end?)` | 1-indexed inclusive line paging with bounded output and offset paging for oversized single lines. Supports read-only virtual log lookups scoped strictly to the active run. |
| `edit_file(path, old, new)` | Requires a non-empty literal `old` match occurring exactly once (counting overlaps). Preserves untouched bytes and file modes; returns numbered candidate snippets on ambiguity. |
| `write_file(path, content)` | Exclusive creation of new UTF-8 files (with safe parent directory creation). Never overwrites existing paths. |
| `bash(command, timeout_s?)` | Non-interactive, clean-environment shell inside the disposable workspace copy (`60s` default, capped at `600s` within remaining session deadline). Unclean exits or timeouts discard shell mutations without corrupting prior confirmed checkpoints. |

---

## v1.0.0 Benchmark Results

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

## Requirements & Quickstart

### Prerequisites

* **OS:** Fedora Linux (tested on Fedora 45) with **enforcing SELinux** and cgroups v2 enabled.
* **Container Runtime:** Rootless **Podman** with a prebuilt, pinned offline sandbox image (with prepackaged Python wheels and Rust crate caches).
* **Runtime:** Python **3.11+** (standard library only for the core loop).
* **Inference Backend:** Local `llama-server` (`llama.cpp`) bound to a loopback address (`127.0.0.1`), configured with `--no-context-shift`, `-np 1`, and `--jinja`.

### Installation

```bash
git clone git@github.com:USERNAME/agent_monolith.git
cd agent_monolith
git checkout v1.0.0
python3 -m pip install -e .
```

### Preflight Verification (`doctor`)

Before running tasks, verify GPU visibility, SELinux enforcement, rootless Podman limits, model/template hashes, and `llama-server` connectivity:

```bash
agent-monolith doctor
```

### Running a Task

Start from a clean Git commit in your target repository (dirty working trees are refused by default) and supply an isolated, owner-only temporary directory:

```bash
agent-monolith run \
  --repo /path/to/clean/repo \
  --commit HEAD \
  --task "Fix the off-by-one boundary error in pagination.py" \
  --check "pytest tests/test_pagination.py" \
  --temp-dir /path/to/private/tmp
```

* **`--check`** runs independently in a fresh isolated copy after the agent finishes (or at an eligible safe stop).
* **Output:** Produces a reviewable unified diff, a structured JSON summary with a deterministic terminal status (`verified`, `unverified`, `failed_checks`, `exhausted_budget`, `stalled`, `interrupted`, `context_limit`, `unknown_state`, or `infra_failure`), and never modifies the source checkout directly.

---

## Cleanup & Operations

Every invocation enforces container termination and removal before proceeding, and restarts reap any abandoned run containers. To audit or clean up manually after an unexpected host interruption:

```bash
# Verify zero active or leaked containers remain
podman ps -a

# Remove any stopped run containers if needed
podman container prune -f
```

Raw tool output logs are purged by default upon run completion; only structured journals, patch hashes, and metrics are retained.

---

## Known Limitations (v1.0.0)

* **Single-slot execution:** Built for one active session per `llama-server` slot at a 32,768-token context window.
* **Cross-file Rust signature propagation (`R3`):** When updating a function signature to return `Result`, the agent frequently stalls on compiler mismatches (`E0277`) in downstream callers without targeted post-edit diagnostics.
* **Streaming Unicode boundaries (`R5`):** Multi-byte UTF-8 boundary handling in streaming Rust parsers succeeded in 1/3 holdout trials.
* **Disabled optional features:** Workspace scope guidance, automatic post-edit hooks, completion reminders, working scratchpad notes, and mid-run context rebuilding were evaluated in Phase 5 and left **disabled** in v1.0.0 because they either regressed solve rates or never activated within the 32K window.
* **Run-to-run variance at `temperature=0`:** Minor non-determinism in `llama.cpp` GPU execution still produces occasional variance across identical seeds (`seed=42`).
* **Kernel trust boundary:** Rootless Podman containers share the host kernel; use a disposable VM if running untrusted or hostile repositories.
