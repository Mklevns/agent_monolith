# Monolith local console

Open http://127.0.0.1:8787 on the workstation. This is a companion to the v1 harness. It calls the production module in the configured root and never changes the model's tool list. It uses Python's standard library, local CSS, inline icons and no external network services.

## On this workstation

The user service is agent-monolith.service. View it with `systemctl --user status agent-monolith`. The three initial repositories are clean working copies. To add your own, run the following from the directory containing this README while the slot is idle.

```bash
python3 server.py --repo my-project /absolute/path/to/clean-checkout
systemctl --user restart agent-monolith
```

The name is the dropdown label. Reusing a name changes its local mapping. Register only trusted, ordinary Git checkouts. The CLI reads the exact HEAD and refuses dirty or unsupported checkouts. Select editable files and optionally read-only or new files in New run. Enter one relative path per line, without a leading ./ or slash. Mention the intended paths explicitly in the task. Add a trusted offline check. It will run inside a disposable rootless container. Review every exported patch before applying it. Re-run opens an editable form using the current checkout HEAD.

## Campaign progress

To show a progress bar for a benchmark campaign in the sidebar, register its evidence directory and number of attempts, then restart the service. The console only reads `events.json` and `PAUSE` there. It never starts, pauses or changes a run.

```bash
python3 server.py --campaign "Phase 7 sentinel" ~/claude/evidence/p7 32
systemctl --user restart agent-monolith
```

Remove it with `python3 server.py --forget-campaign "Phase 7 sentinel"`.

## Antigravity

The stdio server is registered as monolith in ~/.gemini/config/mcp_config.json. It offers two tools. monolith_status returns a coarse last-run status and the local URL. monolith_draft places one text-only draft in the console. Ask Antigravity to use monolith_draft with the task description. In the console choose Review, select the repository, enter file paths and supply your own check. Starting requires a local operator. The bridge cannot run commands or fetch source, credentials, patches, prompts or logs. Anything entered in Antigravity is subject to that application's own processing. Keep sensitive material local.

The Integrations page shows the last MCP initialization, not a continuous heartbeat. If a draft is already pending, review or dismiss it first. Remove only the monolith entry from mcpServers to disconnect, then restart Antigravity. To turn off the UI use `systemctl --user disable --now agent-monolith.service` when idle.

## Fresh installation

First qualify the CLI in a trusted directory using the production instructions. Build the routes executable there. Use a separate console checkout. Save the following example as a private JSON file outside the project, replacing the paths.

```json
{
  "root": "/absolute/path/to/qualified/harness",
  "model": "/absolute/path/to/model.gguf",
  "repos": {"Example": "/absolute/path/to/clean-repository"},
  "history": []
}
```

```bash
umask 077
/usr/bin/python3 server.py --configure /absolute/path/to/config.json --antigravity
/usr/bin/python3 server.py
```

Omit --antigravity to use the web app alone. Restart Antigravity after registration. Keep this directory in place. The installed adapter uses its absolute path. Existing unrelated MCP entries are retained. Console state is private to the user under ~/.local/state/agent-monolith. Harness evidence remains in the selected root under evidence/M3. The optional history array references trusted local attempt directories with id, path, repo, title and started (Unix seconds) fields. Do not commit local state, evidence or configuration.

## Boundaries and checks

The HTTP listener binds IPv4 loopback only. Use the exact address. Requests that modify state require a matching origin and per-service token. This assumes a trusted single-user machine. Other local processes can access loopback, so do not proxy, port-forward or expose this server publicly. Never use an untrusted harness root. The web console has one live slot. If a run is interrupted check its journal and sandbox before starting another. Use the CLI recovery instructions for abnormal shutdowns. Historical runs display recorded verdicts. The web app checks patch bytes against the recorded digest before making them available.

Run `python3 -B -m unittest discover -s console -v` from the repository root. The tests use isolated state and no GPU or model calls.

## Runtime options and review

Configure the trusted harness directory with `root`. For a process driver, set `model` and optionally `routes`, `gpus` (a comma-separated string) and `pins` (a JSON file path). For warm inference set `endpoint` to a trusted origin such as `http://127.0.0.1:8080` and omit routes, GPUs and threads. The server must have one slot. A model path in this mode checks the filename only. Model and driver hash pins require the process driver.

Optional integer defaults are `ctx` (32768), `max_requests` (30), `timeout` in seconds (1200), `max_tokens` per reply (2048) and `threads` (8). Expand **Runtime and check sharing** to override them for one run. Empty fields inherit defaults. Sharing starts unchecked each time.

In **New run**, search tracked paths and add each to Editable or Read-only. You can also paste one path per line. New paths go in New files. The picker caches approved paths until HEAD changes. Review the diff before using **Copy apply command**. It copies a shell-quoted dry run with `--check`. The console never applies a patch. Remove that flag locally only after review. Unverified patches also require explicit acceptance via `--allow-unverified`.
