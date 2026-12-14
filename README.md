# NeoCSCP MCP

**Operate a running NeoCSCP machine from an MCP client.** This repository provides a local, stdio-based MCP server that turns NeoCSCP's mailbox interface into named tools, live catalog resources, debugger hooks, and an X1-family workflow prompt.

The server is a separate process: it writes mailbox requests and waits for the running emulator's replies. It does not include emulator code, ROMs, menu extracts, or a copy of NeoCSCP documentation. Machine and device information is queried from the active application.

## What an MCP client gets

- Tools for the documented `device.*`, `observe.*`, `control.*`, `media.*`, `menu.*`, and `debugger.*` mailbox operations. Tool names use underscores, for example `control.key` becomes `control_key`.
- `neocscp://machine-catalog`, which fetches the current catalog from the running application when read.
- `neocscp://debugger-reference`, which returns the live catalog's debugger subsection; the running application remains authoritative for debugger arguments and breakpoint kinds.
- `neocscp://operator-guide` and the `operate_x1_family` prompt for an in-context workflow.
- `observe_screenshot`, which returns mailbox metadata and the captured PNG as an MCP image.
- `observe_shell_screenshot`, which returns mailbox metadata and the shell-inclusive frame as an MCP image.
- `debugger_hook_register`, `debugger_hook_list`, `debugger_hook_remove`, `debugger_wait`, and `debugger_frame_signature` for breakpoint notifications and polled screen conditions.

## Install

Python 3.10 or later is required. From this repository:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e .
```

## Start a mailbox session

Launch the desired NeoCSCP machine executable separately, using a **new mailbox directory for every emulator session** and a home ini that points to an existing machine home:

```sh
mkdir -p "$HOME/.local/share/neocscp/sessions/x1turbo-01"
printf '[home]\nfolder = %s\n' "$HOME/Documents/NeoCSCP/x1turboROM" > /tmp/x1turbo-mcp.ini
/path/to/x1turbo --mailbox-dir "$HOME/.local/share/neocscp/sessions/x1turbo-01" --home-ini /tmp/x1turbo-mcp.ini
```

The home directory should already exist. The ini needs a `[home]` section and a `folder` entry. On macOS, mailbox mode is windowless by default; add `--windowed` to show the application window and make a shell-inclusive frame available. Keep `--mailbox-dir` enabled for MCP communication.

## Connect an MCP client

Configure the client to run this local command using stdio. Use absolute paths for both the Python executable and mailbox directory:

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

After connecting, read `neocscp://machine-catalog` for the live device catalog and `neocscp://operator-guide` for operating notes. For example, call `control_key` with `{"action":"tap","virtual_key":"VK_A"}`, then `observe_screenshot` to inspect the displayed frame. The X1-family key names include values such as `VK_A` and `VK_RETURN`.

The server checks the mailbox reply's outer status and preserves the decoded payload, including any `error` value. Deferred operations are matched by their unique request ID, so startup notifications and other replies do not get mistaken for the requested result. Raw memory reads with `invalid_argument` and a positive `byte_count` are surfaced as `mcp_outcome: "partial_success"` so useful bytes are not mistaken for a failed tool call.

## Runtime compatibility

Live catalog access depends on the running machine binary routing the `device.catalog` mailbox command to its catalog controller. This server does not fabricate or bundle catalog data. If the binary replies with `unsupported` / `unknown_command`, use a build with that mailbox handler enabled; the E2E script reports the catalog blocker while still checking key input and frame capture.

## Important behavior

- The mailbox directory is a session spool, not a reusable profile. Start a fresh one when starting a new emulator process.
- Mailbox mode is windowless on macOS by default; use `--windowed` when `observe_shell_screenshot` needs the visible application shell. Screenshot tools return app-produced frame artifacts, not arbitrary desktop captures.
- Read `neocscp://debugger-reference` before using debugger tools. Hook notifications arrive as MCP info-level logging messages; listen for logging notifications in the client.
- `observe.tap_audio` events describe tap feedback, not PCM audio samples.
- On PC-8001, mailbox hard reset does not enter the floppy IPL route.
- Do not put ROM files in this repository; the running machine reads its own home folder.

## Development and E2E

```sh
.venv/bin/python -m pip install -e '.[test]'
.venv/bin/python -m pytest

# Optional live smoke test; starts the supplied x1turbo executable headlessly.
.venv/bin/python scripts/e2e_x1turbo.py \
  --app-binary /path/to/x1turbo \
  --home-folder "$HOME/Documents/NeoCSCP/x1turboROM"
```

The smoke test creates a private per-run home ini and mailbox beneath `.test-run/`. It symlinks only the required X1 ROM/font files from the supplied home into that temporary home, connects through the MCP Python client, reads the live catalog, sends a key, and verifies that `observe_screenshot` returns a PNG image block.

## License

This repository is licensed under the MIT License. It is maintained separately from the NeoCSCP source tree; no GPL source or documentation text is copied here.
