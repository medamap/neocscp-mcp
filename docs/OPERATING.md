# Local operating notes

`neocscp-mcp` attaches to a NeoCSCP process that has already been started with `--mailbox-dir`. The emulator remains the owner of its mailbox; the MCP process only appends command envelopes and correlates reply envelopes by request ID.

## Session checklist

- Give each app process a newly created mailbox directory. Do not point two MCP servers at one mailbox session.
- On macOS, prepare the home ini before starting the app. It must include `[home]` and `folder = <existing-directory>`.
- Start the application with `--mailbox-dir` and `--home-ini`, then start `neocscp-mcp --mailbox-dir <same-directory>` through an MCP client's stdio configuration. Mailbox control and display mode are independent: use `--windowed` when a shell-inclusive frame is needed, and pass `--headless` only when headless execution is intended.
- Read the live machine-catalog resource before choosing device-specific operations, keys, or targets. The server contains no baked-in machine catalog.
- For a visual check, use `observe_screenshot`. The MCP result contains frame metadata and, when the app produced the PNG artifact, an image block.

## Screenshot frame selection

Use `observe_screenshot` for the guest-only machine display. Use `observe_shell_screenshot` when you need the visible application window and surrounding shell in the captured frame. These tools return distinct frame sources with their own metadata and PNG; choose the source that matches whether the host shell should appear.

Mailbox responses can arrive after a frame boundary. The server waits for the matching request ID instead of assuming that the next line belongs to its latest command. Check both the envelope status and the decoded command payload; a payload-level error can exist even when an outer response was received.

## Supported operations

Dedicated tools mirror the documented command families: catalog queries (`device_catalog`, `device_describe`, `device_dump`); observation (`observe_list`, `observe_targets`, `observe_memory`, `observe_screenshot`, `observe_shell_screenshot`, `observe_error`); controls (`control_key`, `control_key_send`, `control_mouse`, `control_joystick`, `control_reset`, `control_wait_vblank`, `control_error`); media (`media_list`, `media_slots`, `media_state`, `media_status`, `media_query`, insert/mount/open, eject/unmount/close, recent and menu); menu query/invoke; and the 19 live-catalog-declared debugger tools. The general `mailbox_command` entry accepts only topics registered by the server.

`control_key` uses an action such as `tap` and a virtual key documented by the live catalog or active machine reference. A name such as `VK_A` is only an example when that machine declares it. For machine-specific behavior, consult the live catalog and reply rather than assuming a device configuration. Mailbox control does not determine display mode: use `--windowed` for the visible shell or explicit `--headless` for headless execution. `observe.tap_audio` is event feedback rather than PCM, and PC-8001 hard reset is not a floppy IPL operation.

Before issuing debugger commands, read `neocscp://debugger-reference`; its command argument declarations and breakpoint kinds come from the active application. See [Debugger tools and observation hooks](DEBUGGING.md) for the MCP-side reference, including breakpoint notifications with register snapshots, OCR text matching, frame hashes, image-feature matching, registration lifecycle, notification throttling, and timeout waits. Listen for info-level MCP logging notifications to receive hook events.

For raw memory reads, preserve the original envelope and payload. If the envelope status is `invalid_argument` but `payload.byte_count` is greater than zero, the MCP wrapper marks the response `partial_success`; consume those returned bytes rather than treating the result as an empty read.
