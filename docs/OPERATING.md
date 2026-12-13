# Local operating notes

`neocscp-mcp` attaches to a NeoCSCP process that has already been started with `--mailbox-dir`. The emulator remains the owner of its mailbox; the MCP process only appends command envelopes and correlates reply envelopes by request ID.

## Session checklist

- Give each app process a newly created mailbox directory. Do not point two MCP servers at one mailbox session.
- On macOS, prepare the home ini before starting the app. It must include `[home]` and `folder = <existing-directory>`.
- Start the emulator with mailbox mode, then start `neocscp-mcp --mailbox-dir <same-directory>` through an MCP client's stdio configuration.
- Read the live machine-catalog resource before choosing device-specific operations. The server contains no baked-in machine catalog.
- For a visual check, use `observe_screenshot`. The MCP result contains frame metadata and, when the app produced the PNG artifact, an image block.

Mailbox responses can arrive after a frame boundary. The server waits for the matching request ID instead of assuming that the next line belongs to its latest command. Check both the envelope status and the decoded command payload; a payload-level error can exist even when an outer response was received.

## Supported operations

Dedicated tools mirror the documented command families: catalog queries (`device_catalog`, `device_describe`, `device_dump`); observation (`observe_list`, `observe_targets`, `observe_memory`, `observe_screenshot`, `observe_error`); controls (`control_key`, `control_key_send`, `control_mouse`, `control_joystick`, `control_reset`, `control_wait_vblank`, `control_error`); media (`media_list`, `media_slots`, `media_state`, `media_status`, `media_query`, insert/mount/open, eject/unmount/close, recent and menu); and menu query/invoke. The general `mailbox_command` entry accepts only topics registered by the server.

`control_key` uses an action such as `tap` and a virtual key such as `VK_A`. For machine-specific behavior, consult the live catalog and the reply rather than assuming a device configuration. The app's own mailbox caveats remain relevant: the Mac mailbox launch is windowless, `observe.tap_audio` is event feedback rather than PCM, and PC-8001 hard reset is not a floppy IPL operation.
