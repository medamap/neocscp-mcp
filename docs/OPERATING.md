# Local operating notes

`neocscp-mcp` can start unbound and launch a machine through its MCP wizard. Startup-bound mode with `--mailbox-dir` remains available for compatibility and manual workflows. The emulator owns its mailbox; the MCP server appends command envelopes and matches replies by request ID.

## Recommended: launch through MCP

- Start the MCP server without `--mailbox-dir`. Configure a known search location with `NEOCSCP_APP_ROOT` or `--app-root`; otherwise the wizard asks for an app directory.
- Call the `launch_machine` prompt or tool with the requested human-readable machine name. The wizard searches real app bundles and returns explicit choices when multiple variants match. Do not guess a variant.
- The wizard reads the selected app's ini and resolves `[home] folder`. If the entry is missing or empty, answer the home-folder question through `wizard_answer`. If the selected directory does not exist, creation requires the user's confirmation.
- The wizard writes the ini, creates a fresh mailbox directory, launches the existing app with `--mailbox-dir`, `--home-ini`, and `--config`, and waits for a live `device.catalog` reply before binding the session. A failed catalog check is a failed launch and the child process is stopped.
- When the client supports MCP elicitation, questions are asked in-band; otherwise the tool returns a structured `needs_input` payload with a `flow_id`. Send the user's answer back through `wizard_answer` so the same wizard flow continues.
- Use `session_status` for the bound machine, mailbox directory, app PID, and session origin. `close_session` stops a wizard-launched app. Wizard-launched processes are also stopped when the MCP server exits.

## Manual fallback: attach or startup-bound mode

- To connect to an already-running app, call `attach_session` with its mailbox directory. The server verifies that the live catalog responds before binding. Closing an attached session only detaches; the app is never terminated by the server.
- For a legacy client configuration, start the MCP server with `--mailbox-dir <same-directory>` after starting the app yourself. Use a new mailbox directory for every app process.
- `scripts/start_session.py` remains available when the executable and an existing home folder are already known. It launches the app, waits for mailbox spools, and prints a startup-bound MCP configuration.

## Operating the bound machine

- Read `neocscp://machine-catalog` before choosing device-specific operations, keys, or targets. The active application is authoritative; the server does not contain a baked-in machine catalog.
- Use only identifiers and values documented by the live catalog or active machine reference. Check both the outer mailbox status and any payload `error` field.
- For visual inspection, use `observe_screenshot` for the guest-only display or `observe_shell_screenshot` for a shell-inclusive frame. These tools return frame metadata and, when available, the matching PNG image.
- Read `neocscp://debugger-reference` before debugger operations. Breakpoint and polled observation helpers are documented in [Debugger tools and observation hooks](DEBUGGING.md).
- Mailbox control and display mode are independent. Use `--windowed` when the visible application shell is needed and use `--headless` only when headless execution is intended.
- `observe.tap_audio` reports tap-feedback events rather than PCM audio. PC-8001 hard reset does not take the floppy IPL route.
