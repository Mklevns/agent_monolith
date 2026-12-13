# Phase 2 · Deterministic tools

**Passed on Fedora.** Host run `evidence/M2/1797151117875792571` passed all four M2 gates and repeated the four M1 gates successfully. Freeze schema version 1.0.0 for Phase 3 with one 32,768-token slot.

## Run the acceptance suite

From the existing trusted project directory, as the same ordinary user who passed Phase 1, run the following command.

```bash
python3 -m agent_harness phase2
```

The workspace already has a rebuilt routes executable. From the source archive, rebuild it first with `bash build.sh` against the Phase 0 llama.cpp checkout and put the GGUF in the project directory or pass `--model /path/to/model.gguf`. This command uses the CPU for model protocol checks and reads the weights. It does not need an HTTP server. A separate running model may compete for RAM.

The command rebuilds the offline rootfs, imports it into rootless Podman, reruns M1 isolation checks, then sends only predefined test cases through the four tools. The model gets synthetic tool results and cannot dispatch a command. No source checkout is patched. Exit 0 means the integrated suite passed. Exit 1 indicates a failed check and exit 2 indicates blocked infrastructure. See the printed evidence/M2 directory for tools.json, schemas.json, JSONL traces, fixture patches and timings. The manifest records the schemas and model by SHA-256. Rebuilding the helper changes the image digest, so the M1 result for the previous image cannot substitute for this run.

Run `python3 -m unittest discover -s tests -v` for the local regression suite. It needs the existing Fedora system Python, Git and Rust toolchain. Its fixed fixture adapter runs only the enumerated commands in a temporary directory. It is test-only and never selected by the production dispatcher.

## Implementation map

| Module | Responsibility |
| --- | --- |
| agent_harness/schema.py | Version 1.0.0 of the ordered tools and strict JSON choice validation |
| agent_harness/tools.py | Serialized session, call IDs, deadline, provisional tree checks, commit after confirmed teardown |
| agent_harness/tool_helper.py | Image-only file operations and shell wrapper with separate stdout, stderr and exit frames |
| agent_harness/output.py | Serialized size limits, paging, private per-session logs, escaped output |
| agent_harness/sandbox.py and image.py | Bounded streaming callback and immutable helper installed at /opt/tool_helper.py |
| agent_harness/phase2.py | Scripted host acceptance and separate model probes |
| tests/test_phase2.py | Fault injection, fixture replay, exact byte, quota and protocol tests |

## Runtime contract

Acquire the M1 runner lock for the entire session, prepare the updated image and construct `Session(runner, tree, allowed, counter=..., deadline=...)`. Pass a monotonic absolute deadline and the allowed input and output paths. Use `token_counter(driver)` with the updated driver for exact budgeting. The default conservative limit counts every serialized ASCII byte as a potential token. The pinned byte-level tokenizer also uses this bound if token counting fails. Call `close()` in a finally block to purge logs. Access `session.tree` for a copy of accepted changes and use the M1 exporter for patch review.

Dispatch accepts the serialized single choice, including its finish reason. Preserve the original argument JSON so duplicate keys remain detectable. A future HTTP adapter must also reject duplicate keys in the outer response before converting to a dictionary. Only a completed, single function call with a fresh ID can proceed. The caller retains the ID for the matching tool envelope. The function returns a compact JSON string. Preserve that serialization to maintain its size guarantee. A runner error closes the session and retains a short diagnostic in session.failure for the controller. Do not forward that diagnostic to the model.

- **read_file** uses one-based inclusive line ranges and a zero-based Unicode offset within the starting line. Continue with the same path and returned next fields. File rows have numbered prefixes. Log pages omit prefixes so concatenation reproduces the retained decoded text. A log ID is read as log:// followed by the opaque ID. It cannot be written or resolved in a different run.
- **edit_file** requires a nonempty, unique literal match, counting overlaps. Missing or ambiguous matches return numbered hints. An empty replacement deletes the match. Identical content is a no-op. The helper syncs the prepared bytes before same-directory replacement. The parent controller separately verifies the proposed change, untouched text and executable bit.
- **write_file** creates approved missing directories and publishes a fully written temporary file with an exclusive hard link. It removes the temporary name before collection. An existing path is an error. Only the M1 regular UTF-8 file subset is accepted, with 512 files and 4 MiB total. The M1 snapshot format represents the executable bit, not arbitrary Unix metadata.
- **bash** runs in a fresh isolated workspace with pipefail and closed stdin. The timeout defaults to 60 seconds, capped at 600 and the remaining whole seconds. Completed nonzero commands can modify the accepted tree, including exit codes 125 through 127. Timeout discards changes and marks logs incomplete. The preview reflects pipe arrival order. Separate stream IDs preserve stdout and stderr independently. For stderr-only commands log_id aliases stderr_log_id.

## Output and limits

The canonical JSON string fits both 4,000 characters and 1,200 tokens including metadata. Read pages resume without gaps. Shell previews retain head and tail. The private in-memory store keeps up to 2 MiB per command and 16 MiB per session, with at most 256 retained streams. A quota does not stop pipe draining. omitted_bytes counts bytes outside the preview. lost_bytes counts received bytes absent from the retained logs. Check log_complete before assuming an entire stream is available. Invalid output bytes are decoded with replacement for display. Logs are not additional model tools.

## Verification status

The local suite passed 65 tests. The test-only replay recorded 30 tool responses in evidence/M2/local/golden.json. An independent CPU run with the real GGUF passed five native function-call cases and matched all 52 input counts. The fixed cost is 726 tokens, up 46 from the original 680. The empty request costs 734 tokens. Two 20-turn traces and four tokenizer stress cases are included.

## Host acceptance

| Gate | Verified outcome |
| --- | --- |
| M2-01 | Numbered CRLF read, unique Unicode edit, exclusive creation and pipeline failure passed. Exit 125 was preserved as a command result. |
| M2-02 | Rejected invalid edits, destinations and malformed calls. The timed-out command left the accepted workspace unchanged. Local fault injection covers interrupted publication and denied writes. |
| M2-03 | All 30 scripted responses stayed within both caps. Ten log pages reconstructed 1,400 Greek letters and the final newline exactly. The quota case reported 102,849 unretained bytes. The four stress cases peaked at 3,631 characters and 1,153 tokens across separate cases. |
| M2-04 | Five native tool fixtures passed using canned replies. All 52 preflight counts matched actual usage. The 90-second command request was capped at 24 seconds under the remaining budget. |

Each of the 23 timed container starts passed all 15 controls. The schema, root filesystem archive and route driver matched the saved hashes. The unit suite passed all 65 tests again. The approved schema SHA-256 is `207a4c6a8ec533eea1c1d01a65fcd185aebce383bd60f05cd33b43e7dc30a0ff`.

Only scripted calls reached the tools. Phase 3 will test whether the model can autonomously produce independently verified Python and Rust fixes. Automatic hooks remain deferred to Phase 5.
