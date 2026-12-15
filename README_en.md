# NeoCSCP MCP

日本語版: [README.md](README.md) | English: [README_en.md](README_en.md)

**Operate a running NeoCSCP machine from an MCP client.** This repository provides a local, stdio-based MCP server that turns NeoCSCP's mailbox interface into named tools, live catalog resources, debugger hooks, and a machine-agnostic workflow prompt.

The server is a separate process: it writes mailbox requests and waits for the running application's replies. It does not include emulator code, ROMs, menu extracts, or a copy of NeoCSCP documentation. Machine and device information is queried from the active application.

## What an MCP client gets

- Tools for the documented `device.*`, `observe.*`, `control.*`, `media.*`, `menu.*`, and `debugger.*` mailbox operations. Tool names use underscores, for example `control.key` becomes `control_key`.
- `neocscp://machine-catalog`, which fetches the current catalog from the running application when read.
- `neocscp://debugger-reference`, which returns the live catalog's debugger subsection; the running application remains authoritative for debugger arguments and breakpoint kinds.
- `neocscp://operator-guide` and the `operate_machine` prompt for an in-context workflow grounded in the live catalog.
- `observe_screenshot`, which returns mailbox metadata and the captured PNG as an MCP image.
- `observe_shell_screenshot`, which returns mailbox metadata and the shell-inclusive frame as an MCP image.
- `debugger_hook_register`, `debugger_hook_list`, `debugger_hook_remove`, `debugger_wait`, and `debugger_frame_signature` for breakpoint notifications and polled screen conditions.
- The `launch_machine` prompt/tool discovers and starts an app; continue its questions with `wizard_answer`. `attach_session`, `session_status`, and `close_session` support existing apps and session lifecycle.
- The server may start without `--mailbox-dir`; mailbox tools return a structured `no_session` result until a session is bound. Startup-bound mode remains available.

## One-shot setup

Python 3.10 or later is required. From the repository root, run:

```sh
bash scripts/setup.sh
```

The script prepares `.venv` and the test dependency, then prints an MCP client configuration that does not bind to a mailbox at startup. Set `NEOCSCP_APP_ROOT` when running the script to include a known app search root, or configure `--app-root` in the client settings. See [SETUP.md](SETUP.md) for instructions written for an LLM that has been handed this repository.

## Launch from MCP (recommended)

Start the server with the unbound configuration printed by setup, then pass the requested machine name (for example, `PC-8001`) to the `launch_machine` prompt or tool. The wizard searches real apps under `NEOCSCP_APP_ROOT`, then the server's `--app-root`. If several variants match, it returns choices rather than guessing. If no app root is configured, provide the directory through `wizard_answer`.

The wizard reads `[home] folder` from the selected app's ini. If the value is missing or empty, it asks for a home folder; if that directory does not exist, it asks before creating it. After confirmation, it updates the ini, creates a fresh mailbox, launches the app, and binds only after a live `device.catalog` reply. Send all wizard answers through `wizard_answer`. Use `session_status` to inspect the binding and PID; `close_session` stops apps launched by the wizard.

## Manual launch and attach (fallback)

To connect to an app that is already running, pass its mailbox directory to `attach_session`. To prepare a fresh manual session, use the helper with an executable and existing home folder:

```sh
.venv/bin/python scripts/start_session.py \
  --app-binary /path/to/neocscp-machine \
  --home-folder "$HOME/Documents/NeoCSCP/machine-home"
```

The helper creates a fresh mailbox and home ini, launches the app with `--mailbox-dir` and `--home-ini`, waits for its spools, and prints a bound-mode MCP configuration. Add `--windowed` for a visible application shell, or pass `--headless` only when headless execution is intended. The server terminates wizard-launched apps on close or server exit; attached apps are detached but never terminated.

## Connect an MCP client

For the recommended launch-wizard flow, setup emits unbound JSON in this shape. Use the exact JSON it prints, including the absolute interpreter path:

```json
{
  "mcpServers": {
    "neocscp": {
      "command": "/absolute/path/to/neocscp-mcp/.venv/bin/python",
      "args": [
        "-m", "neocscp_mcp"
      ]
    }
  }
}
```

To set a fixed search root, add `"--app-root", "/absolute/path/to/Apps"` to `args`. For the manual fallback, use the bound-mode JSON printed by `scripts/start_session.py`.

After connecting, read `neocscp://operator-guide`, launch a machine through the wizard, and read `neocscp://machine-catalog` for its live device catalog. For example, if the catalog documents `VK_A`, call `control_key` with `{"action":"tap","virtual_key":"VK_A"}`, then call `observe_screenshot` to inspect the displayed frame. Do not assume a key name or device layout from another machine.

The server checks the mailbox reply's outer status and preserves the decoded payload, including any `error` value. Deferred operations are matched by their unique request ID, so startup notifications and other replies do not get mistaken for the requested result. Raw memory reads with `invalid_argument` and a positive `byte_count` are surfaced as `mcp_outcome: "partial_success"` so useful bytes are not mistaken for a failed tool call.

## Runtime compatibility

Live catalog access depends on the running machine binary routing the `device.catalog` mailbox command to its catalog controller. This server does not fabricate or bundle catalog data. If the binary replies with `unsupported` / `unknown_command`, use a build with that mailbox handler enabled; the X1-specific E2E fixture reports the catalog blocker while still checking key input and frame capture.

## Important behavior

- The mailbox directory is a session spool, not a reusable profile. Start a fresh one when starting a new application process.
- Mailbox control and display mode are orthogonal. Use `--windowed` when `observe_shell_screenshot` needs the visible application shell; headless execution happens only when `--headless` is explicitly passed. Screenshot tools return app-produced frame artifacts, not arbitrary desktop captures.
- Read `neocscp://debugger-reference` before using debugger tools. Hook notifications arrive as MCP info-level logging messages; listen for logging notifications in the client.
- `observe.tap_audio` events describe tap feedback, not PCM audio samples.
- On PC-8001, mailbox hard reset does not enter the floppy IPL route.
- Do not put ROM files in this repository; the running machine reads its own home folder.

## Development and E2E

```sh
.venv/bin/python -m pytest

# Optional X1-specific fixture smoke test; the fixture passes --headless explicitly.
.venv/bin/python scripts/e2e_x1turbo.py \
  --app-binary /path/to/x1turbo \
  --home-folder "$HOME/Documents/NeoCSCP/x1turboROM"
```

The X1-specific smoke-test fixture creates a private per-run home ini and mailbox beneath `.test-run/`. It symlinks only the required X1 ROM/font files from the supplied home into that temporary home, connects through the MCP Python client, reads the live catalog, sends a key, and verifies that `observe_screenshot` returns a PNG image block.

## License

This repository is licensed under the MIT License. It is maintained separately from the NeoCSCP source tree; no GPL source or documentation text is copied here.
