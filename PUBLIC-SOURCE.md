# Public v1 source

Use the public main branch. The original v1.0.0 tag points to private benchmark history and is intentionally local. The production Python modules, build script and C++ driver source match that tested tree. The public checkout omits private evidence, machine-specific configuration, weights and build products.

From the repository root on the matching Fedora workstation, set MODEL to the absolute GGUF path. Set LLAMA_ROOT to the CUDA-enabled llama.cpp checkout at e985837fb173deda811150be0f003d585c950504 with its shared libraries in build/bin. The harness launches its own driver. Leave both GPUs free.

```bash
umask 077
export TMPDIR="$(mktemp -d "$PWD/.m1-cache-tmp.XXXXXXXX")"
bash build.sh
python3 -B -m unittest discover -s tests
python3 -B -m agent_harness doctor --model "$MODEL"
python3 -B -m agent_harness phase1
python3 -B -m agent_harness phase2 --model "$MODEL"
python3 -B -m agent_harness phase3 --model "$MODEL"
python3 -B -m agent_harness run --help
```

Use a separate clean Git checkout for a coding task and supply a trusted check compatible with the minimal offline sandbox. Run from the harness root. Inspect the exported patch before applying it. Inspect managed containers with `podman ps -a --filter label=io.agent-harness.phase1=managed`. Avoid system-wide pruning.

The historical replay test skips when both private Phase 4 inputs are absent. Reproducing the original Phase 4–6 campaigns requires private assets including benchmarks/v1/parent.json and archived evidence. P5 and R5 are retired from blind evaluation. Keep local manifests, logs, snapshots and archives out of public commits.
