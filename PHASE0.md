# Phase 0 · Passed at 32,768 tokens

Use one slot, 32,768 tokens and the tested equal layer split as the baseline for M3. This is the largest passing window among three tested sizes. The 65,536-token configuration returned both markers in all three trials but fell 663 MiB short of the GPU 0 headroom requirement. Keep the original 1,024 MiB minimum on each device.

| Context | Marker trials | GPU 0 min free | GPU 1 min free | Short tool tokens/s | Near-limit tokens/s | Decision |
|---:|---:|---:|---:|---:|---:|---|
| 16,384 | 3/3 | 3,134 MiB | 4,698 MiB | 123.8 | 91.3 | Pass |
| 32,768 | 3/3 | 2,231 MiB | 3,896 MiB | 123.3 | 65.6 | Selected |
| 65,536 | 3/3 | 361 MiB | 2,291 MiB | 116.9 | 42.8 | Reject for headroom |

Rates are median decode speeds across five short tool generations or three short boundary replies per window. Memory is sampled device-wide. The sweep reserved 2,048 output tokens and 512 safety tokens. It tested retrieval under long input, not sustained generation at the limit or coding accuracy.

## Acceptance record

- **M0-01 passed.** Five scripted cases and five real native calls at each window, including multiline code. The separate four-slot HTTP smoke test passed all five cases and matched 12 counts. No model-generated commands ran.
- **M0-02 passed.** All 165 sweep counts matched. Static overhead was 680 tokens. At 32,768 the input ceiling is 30,208 including all wrappers, leaving 29,520 beyond the 688-token empty request before any extra tool-result allowance.
- **M0-03 passed at 32,768.** All nine marker pairs were independently checked against their expected hashes. No window selection above 32,768 is justified by the tested settings.
- **M0-04 passed.** Both 20-turn arms began cold. At 32,768, editing an early tag increased turn 11 evaluation from 16 to 174 tokens and prefill from 29.8 to 71.4 ms. Keep normal history append-only.

## Reproduction

The single-slot sweep used linked llama-server handlers from build b13237-e985837fb. Its run directory is `evidence/M0/gpu-1797149306509845105`. See profile.json for model and binary hashes, sweep.json for decisions, and each window's replay.jsonl and gpu.json for samples. The separate HTTP run is `evidence/M0/live-1797149193395300426`. Its short prompts did not establish long-context headroom.

Run `python3 -m agent_harness gpu` with the existing server stopped to repeat the sweep. For a standalone server using the selected settings, run from the project root with port 8080 free.

```bash
~/llama.cpp/build/bin/llama-server -m qwen3-coder-30b-heretic-Q5_K_M.gguf -c 32768 -np 1 -ngl 99 --no-warmup --fit off --jinja --no-context-shift -t 8 --split-mode layer --tensor-split 1,1 --host 127.0.0.1 --port 8080
```

The standalone command is a suggested launch configuration. No running server was reconfigured. M1 isolation and M2 tool validation remain prerequisites for executing model commands.

## Historical CPU diagnostic

The earlier session could not access CUDA or bind sockets. Its observations below refer to that session only. The subsequent host GPU and HTTP runs above supersede its deployment status.

### CPU measurements

| 20-turn arm | Evaluated | Cached | Total prefill ms | Turn 11 evaluated | Turn 11 prefill ms |
|---|---:|---:|---:|---:|---:|
| Append only | 1003 | 16062 | 8685.1 | 16 | 270.3 |
| Early edit | 1161 | 15904 | 9594.7 | 174 | 1076.6 |

The early edit added 158 evaluated tokens. This short replay tests prefix reuse. Timing noise and a single pair preclude an overall speed claim. Median CPU decode across five tool generations was 20.4 tokens/s, with eight threads. This does not predict GPU speed.

### CPU configuration and caveats

- Fedora 45, Ryzen 7 7800X3D, 31,963,948 KiB OS-visible RAM, NVMe-backed Btrfs. Both RTX 5060 Ti models are present in NVIDIA driver metadata. The stated 16 GB per card is user-provided. nvidia-smi failed and CUDA reported no usable device here.
- qwen3-coder-30b-heretic-Q5_K_M.gguf, 21,917,630,528 bytes. SHA-256 `a90f21c70921458da108357979c21fbd076e5064de3e162476c308f379005424`. GGUF metadata advertises 262,144 tokens. The runtime template hash differs from the embedded source hash. Both are recorded separately. The loader also warned that it overrode the type of token 128247. Investigate that warning if parsing changes.
- llama.cpp build 13237 at `e985837fb173deda811150be0f003d585c950504`. Socket binding was denied, so the driver invoked the linked server routes directly. Recheck transport before deploying an HTTP client.
- The initial run allowed multiple calls and yielded zero successful round trips in five cases. Disabling parallel calls and blocking tool selection for the acknowledgment still left a stray tool marker on some replies. A newline stop on the synthetic acknowledgment resolved the fixture. This does not prove reliable autonomous stopping. Keep strict validation.
- In a separate three-case probe, zero and one trailing newlines survived. Two became one. Preserve exact file bytes in M2 and test whitespace explicitly. The probe does not isolate whether generation or parsing lost the newline.
- The SELinux kernel flag read 1 while getenforce reported Disabled inside this session. Podman package 6.2.1 is present. Runtime initialization encountered a read-only host runtime directory. Neither observation establishes M1 isolation.
- 11 unit tests passed. The GPU sampler and near-limit sizing have fixture coverage only. The later host sweep exercised both GPUs.

### CPU evidence map

Under evidence/M0, verified contains the canonical CPU profile, replay, logs and scripted cases. target records the blocked GPU attempt. cpu, single and final are earlier experiments retained for comparison. The directory named final used a no-terminal-newline variant and is superseded by verified. newline contains the separate whitespace experiment. tests.txt captures unit results. See README.md for reproduction.
