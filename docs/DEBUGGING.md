# Debugger tools and observation hooks

This guide explains how to use the MCP-side debugger wrapper. The running emulator remains the authority for command names, required and optional arguments, and breakpoint kinds: read `neocscp://debugger-reference` before issuing a debugger command. That resource returns the `debugger` object from the live `device.catalog`; it is not a copy bundled with this repository.

## Command tools and resources

The server exposes the 19 catalog-declared `debugger.*` mailbox commands as named tools. Their MCP names replace dots with underscores, for example `debugger.break.set` becomes `debugger_break_set`. Pass mailbox arguments inside the tool's `payload` object:

```json
{"payload":{"kind":"bp","address":1344}}
```

Use the command schema in the live debugger resource rather than assuming an argument list from this example. The separate `mailbox_command` entry is available for registered topics that do not have a dedicated named tool.

- `neocscp://machine-catalog` returns the complete live machine catalog.
- `neocscp://debugger-reference` returns only the live debugger subsection.
- `debugger_frame_signature` captures the currently presented frame and returns its dimensions, PNG SHA-256, and a 16-hex-character 8×8 grayscale average-hash feature.

## Hooks and notifications

Call `debugger_hook_register` with a `condition` and `criteria` object. The four conditions are `break_hit`, `text_match`, `frame_hash`, and `image_feature`. A registration returns a `hook_id`; use `debugger_hook_list` to inspect registrations and `debugger_hook_remove` to remove one. A break hook removes only the breakpoint ID it created when its one-shot event fires or when the hook is removed.

Listen for MCP logging notifications to receive hook events. Each match is sent as an info-level message prefixed with `NEOCSCP_HOOK_EVENT`; failures use `NEOCSCP_HOOK_ERROR`. The event includes its hook ID, condition, UTC observation time, match details, and the number of coalesced repeats. Break-hit details include the mailbox hit payload and a register snapshot; a register-read failure is included in the event instead of suppressing the hit.

Registration options:

- `once` defaults to `true`. Set it to `false` for a continuing hook.
- `poll_interval_ms` defaults to 1000 and accepts 100–10000 ms for observation hooks.
- `throttle_ms` defaults to 1000 and limits repeated notifications; suppressed repeats are summarized in the next delivered event.
- `stable_for_ms` defaults to 0 and can require a continuous observation match for up to 600000 ms.

### Condition criteria

| Condition | Criteria |
| --- | --- |
| `break_hit` | Required `kind` and integer `address`; optional `device_key`, `mask`, and `check_point`. `kind` must be one of the five values declared by the live catalog. The hook observes matching `debugger.break_hit` events and reads registers when a hit arrives. |
| `text_match` | Required non-empty `contains`; optional boolean `case_sensitive` (default `false`). The server OCRs each presented frame using macOS Vision when Swift is available, or Tesseract when Swift is unavailable. |
| `frame_hash` | `{"mode":"changed"}` watches for a PNG SHA-256 different from its registration baseline. Optionally provide `since_sha256`. Use `{"mode":"equals","sha256":"<64 hex characters>"}` to match an exact frame. |
| `image_feature` | Required `feature_hash` (16 hexadecimal characters, from `debugger_frame_signature`); optional integer `max_distance` (0–64, default 6) sets the accepted Hamming distance. This is a coarse visual similarity feature, not semantic image recognition. |

Example text hook:

```json
{
  "condition": "text_match",
  "criteria": {"contains": "READY", "case_sensitive": false},
  "once": true,
  "poll_interval_ms": 500
}
```

Example frame-change hook:

```json
{
  "condition": "frame_hash",
  "criteria": {"mode": "changed"},
  "once": false,
  "throttle_ms": 1500
}
```

## Waiting for a condition

`debugger_wait` uses the same `condition` and `criteria` model as hook registration, with a timeout from 0.1 to 3600 seconds. It returns `status: "matched"` with the event, `status: "timeout"` when the deadline passes, or `status: "error"` if the observer fails. The temporary hook is removed when the wait ends.

Example:

```json
{
  "condition": "frame_hash",
  "criteria": {"mode": "changed"},
  "timeout_seconds": 5,
  "poll_interval_ms": 250
}
```

For raw memory reads, a mailbox envelope may report `invalid_argument` while still returning bytes because the requested range extends beyond available data. When `payload.byte_count` is a positive integer, the MCP result preserves the original envelope and payload and adds `mcp_outcome: "partial_success"`; clients should use the returned bytes rather than treating that response as a failed tool call.

## Future semantic overlay design

A future AI-assisted overlay may add human-readable explanations, navigation hints, or suggested workflows alongside the catalog. The catalog remains the sole source of machine structure: the overlay must not replace catalog values or silently add command arguments. Every overlay reference should be validated against the live catalog and its digest. If an annotation contradicts a catalog-declared key, type, target, or supported operation, the server should return an explicit conflict with the offending catalog path and digest instead of merging it. This is a design note only; semantic overlay generation and merging are not implemented by this release.
