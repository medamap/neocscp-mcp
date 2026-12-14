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

## One-shot setup

Python 3.10 or later is required. From the repository root, run:

```sh
bash scripts/setup.sh
```

The script creates `.venv`, installs the package and its test dependency, creates a mailbox directory, and prints MCP client configuration JSON with absolute paths. Set `NEOCSCP_MAILBOX_DIR` to choose a different directory. The setup mailbox is an empty destination until a NeoCSCP application is started with it. See [SETUP.md](SETUP.md) for instructions written for an LLM that has been handed this repository.

## Start a mailbox session

Use the session helper with an application executable and an existing machine home folder:

```sh
.venv/bin/python scripts/start_session.py \
  --app-binary /path/to/neocscp-machine \
  --home-folder "$HOME/Documents/NeoCSCP/machine-home"
```

The helper creates a fresh mailbox directory and a home ini, starts the application with `--mailbox-dir` and `--home-ini`, waits for the mailbox spools, and prints the matching MCP client configuration. Add `--windowed` when you need the visible application shell, or pass `--headless` explicitly when headless execution is intended. Mailbox control and display mode are independent.

## Connect an MCP client

The setup script and session helper emit JSON in this shape. Use the exact JSON they print, including the absolute interpreter and mailbox paths:

```json
{
  "mcpServers": {
    "neocscp": {
      "command": "/absolute/path/to/neocscp-mcp/.venv/bin/python",
      "args": [
        "-m", "neocscp_mcp",
        "--mailbox-dir", "/absolute/path/to/mailbox-session"
      ]
    }
  }
}
```

After connecting, read `neocscp://machine-catalog` for the live device catalog and `neocscp://operator-guide` for operating notes. For example, if the running machine's catalog documents `VK_A`, call `control_key` with `{"action":"tap","virtual_key":"VK_A"}`, then call `observe_screenshot` to inspect the displayed frame. Do not assume a key name or device layout from another machine.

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
