"""Local stdio MCP server exposing NeoCSCP mailbox operations."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Any

from pydantic import Field
from typing_extensions import Annotated
from mcp.server.fastmcp import Context, FastMCP, Image

from .mailbox import MailboxClient, MailboxError, MailboxReply
from .hooks import HookError, HookManager


COMMANDS: dict[str, str] = {
    "device.catalog": "Fetch the live machine and device catalog from the running emulator.",
    "device.describe": "Describe one device from the live catalog; payload normally contains device_key.",
    "device.dump": "Read a catalog-declared device region or register; payload normally contains device_key and target_key.",
    "observe.list": "List the targets the running machine can expose for observation.",
    "observe.targets": "Resolve observation targets such as devices or memory areas.",
    "observe.memory": "Read a bounded region of emulator memory.",
    "observe.screenshot": "Capture the latest presented display frame; the tool also returns its PNG image.",
    "observe.shell.screenshot": "Capture the latest full application-window frame including the surrounding shell; the MCP result also includes its PNG image and frame metadata.",
    "observe.error": "Read the most recent observation error details.",
    "control.key": "Send one virtual-key action. Typical fields are action and virtual_key, for example tap and VK_A.",
    "control.key_send": "Send a sequence of virtual-key input events.",
    "control.mouse": "Send a mouse movement or button action.",
    "control.joystick": "Send a joystick input state.",
    "control.reset": "Reset the emulated machine.",
    "control.wait_vblank": "Wait for a vertical-blank boundary; the reply may be deferred.",
    "control.error": "Read the most recent control-operation error details.",
    "media.list": "List media attached to the emulated machine.",
    "media.slots": "Inspect available media slots and drives.",
    "media.state": "Read current media insertion state.",
    "media.status": "Read media status.",
    "media.query": "Query media state and related metadata.",
    "media.insert": "Insert a media image into a selected drive or slot.",
    "media.mount": "Mount a media image into a selected drive or slot.",
    "media.open": "Open a media image in a selected drive or slot.",
    "media.eject": "Eject media from a selected drive or slot.",
    "media.unmount": "Unmount media from a selected drive or slot.",
    "media.close": "Close media in a selected drive or slot.",
    "media.recent": "List recently used media.",
    "media.menu": "Inspect or open the media menu.",
    "media.open_menu": "Open the media menu.",
    "menu.query": "Inspect the running machine's menu structure.",
    "menu.invoke": "Invoke a supported menu action by its command identifier.",
}

DEBUGGER_COMMANDS: dict[str, str] = {
    "debugger.status": "Read the live debugger status.",
    "debugger.break.set": "Set one catalog-declared execution or watch breakpoint.",
    "debugger.break.clear": "Clear catalog-declared debugger breakpoints.",
    "debugger.break.list": "List catalog-declared debugger breakpoints.",
    "debugger.break.enable": "Enable catalog-declared debugger breakpoints.",
    "debugger.break.disable": "Disable catalog-declared debugger breakpoints.",
    "debugger.halt": "Halt the active CPU through its mailbox debugger.",
    "debugger.resume": "Resume the active CPU through its mailbox debugger.",
    "debugger.step": "Single-step the active CPU.",
    "debugger.step_over": "Step over the current instruction.",
    "debugger.registers": "Read the active CPU register snapshot.",
    "debugger.register.read": "Read one named CPU register.",
    "debugger.register.write": "Write one named CPU register.",
    "debugger.disasm": "Disassemble a catalog-declared address range.",
    "debugger.trace": "Read the active CPU trace.",
    "debugger.symbols.load": "Load symbol text into the active debugger session.",
    "debugger.symbols.list": "List symbols loaded in the active debugger session.",
    "debugger.symbols.clear": "Clear symbols from the active debugger session.",
    "debugger.target": "Select or list debugger targets.",
}
COMMANDS.update(DEBUGGER_COMMANDS)

_GUIDE = """# Operating a local NeoCSCP session through MCP

1. Start one NeoCSCP machine executable with `--mailbox-dir <fresh-directory>` and a valid `--home-ini <file>`.
2. Point this MCP server at that same mailbox directory. The server communicates with the running process; it does not bundle emulator code or machine data.
3. Read `neocscp://machine-catalog` before choosing machine-specific devices, targets, or keys. The running process is authoritative; `device_catalog`, `device_describe`, and `device_dump` query its live catalog directly.
4. Use `control_*`, `media_*`, and `menu_*` tools as needed. Choose only identifiers and values supported by the live catalog or machine reference, and check replies for both the outer mailbox status and any payload `error` field.
5. Before debugger operations, read `neocscp://debugger-reference` for the active application's command arguments and breakpoint kinds. Use `debugger_hook_register` or `debugger_wait` for breakpoint and polled screen conditions.
6. Use `observe_screenshot` for the guest-only display frame, or `observe_shell_screenshot` for a shell-inclusive frame from the visible application. Both tools return metadata and the matching PNG image; select based on which frame you need to inspect.

Start a new mailbox directory for every application session. Mailbox control and display mode are independent: use `--windowed` when the visible application shell is needed for a shell-inclusive frame, and use `--headless` only when headless execution is intended. The home ini must contain a `[home]` section with a `folder` entry pointing to an existing home directory. `observe.tap_audio` reports tap-feedback events, not PCM audio. A PC-8001 hard reset does not take the floppy IPL boot path.

For `control_key` and `control_key_send`, use virtual-key names documented by the live catalog or the active machine reference. Names such as `VK_A` and `VK_RETURN` are examples only when that machine documents them; never infer a key set from another machine. Media paths are passed to the running app and should refer to files accessible on this computer.
"""


def _pretty_reply(reply: MailboxReply) -> str:
    result = reply.as_dict()
    if (
        reply.envelope.get("status") == "invalid_argument"
        and isinstance(reply.payload, dict)
        and type(reply.payload.get("byte_count")) is int
        and reply.payload["byte_count"] > 0
    ):
        # The application intentionally returns useful partial raw-read data
        # with invalid_argument when a requested range extends past the end.
        result["mcp_outcome"] = "partial_success"
    return json.dumps(result, ensure_ascii=False, indent=2)


def _find_debugger_section(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        section = value.get("debugger")
        if isinstance(section, dict):
            return section
        for child in value.values():
            found = _find_debugger_section(child)
            if found is not None:
                return found
    elif isinstance(value, list):
        for child in value:
            found = _find_debugger_section(child)
            if found is not None:
                return found
    return None


def _build_tool(server: FastMCP, mailbox: MailboxClient, command: str) -> None:
    tool_name = command.replace(".", "_")
    description = COMMANDS[command] + " Supply command arguments in the payload object."

    async def handler(
        payload: Annotated[
            dict[str, Any] | None,
            Field(description="Flat JSON object of mailbox command arguments; omit when the command needs none."),
        ] = None,
    ):
        try:
            reply = await asyncio.to_thread(mailbox.request, command, payload or {})
        except (MailboxError, ValueError) as exc:
            return f"Mailbox request failed: {exc}"
        result: list[Any] = [_pretty_reply(reply)]
        if command in {"observe.screenshot", "observe.shell.screenshot"}:
            image_path = mailbox.image_for_reply(reply)
            if image_path is not None:
                try:
                    result.append(Image(path=image_path))
                except OSError as exc:
                    result.append(f"The screenshot metadata was returned, but its PNG could not be opened: {exc}")
        return result if len(result) > 1 else result[0]

    handler.__name__ = tool_name
    handler.__doc__ = description
    server.tool(name=tool_name, description=description)(handler)


def create_server(mailbox: MailboxClient) -> FastMCP:
    server = FastMCP(
        name="NeoCSCP Local Mailbox",
        instructions=(
            "Control a running NeoCSCP emulator through its local file mailbox. "
            "Read neocscp://operator-guide and neocscp://machine-catalog first; read neocscp://debugger-reference before debugger operations. "
            "The catalog is retrieved from the active emulator, not bundled data."
        ),
        log_level="WARNING",
    )

    @server.resource(
        "neocscp://machine-catalog",
        name="Live machine catalog",
        description="Queries device.catalog on the currently running NeoCSCP mailbox session.",
        mime_type="application/json",
    )
    async def machine_catalog() -> str:
        try:
            reply = await asyncio.to_thread(mailbox.request, "device.catalog", {})
            return json.dumps(reply.payload, ensure_ascii=False, indent=2)
        except (MailboxError, ValueError) as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False, indent=2)

    @server.resource(
        "neocscp://debugger-reference",
        name="Live debugger reference",
        description="Returns the debugger section from device.catalog on the running application.",
        mime_type="application/json",
    )
    async def debugger_reference() -> str:
        try:
            reply = await asyncio.to_thread(mailbox.request, "device.catalog", {})
            if reply.envelope.get("status") != "ok":
                return json.dumps({"error": "device.catalog did not succeed", "envelope": reply.envelope}, ensure_ascii=False, indent=2)
            section = _find_debugger_section(reply.payload)
            if section is None:
                return json.dumps({"error": "live catalog has no debugger section"}, ensure_ascii=False, indent=2)
            return json.dumps(section, ensure_ascii=False, indent=2)
        except (MailboxError, ValueError) as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False, indent=2)

    @server.resource(
        "neocscp://operator-guide",
        name="Local operating guide",
        description="Original MCP-side quick guide for starting and operating a mailbox session.",
        mime_type="text/markdown",
    )
    def operator_guide() -> str:
        return _GUIDE

    @server.prompt(
        name="operate_machine",
        description="A machine-agnostic MCP workflow grounded in the running machine's live catalog.",
    )
    async def operate_machine() -> str:
        try:
            reply = await asyncio.to_thread(mailbox.request, "device.catalog", {})
            if reply.envelope.get("status") == "ok":
                catalog: Any = reply.payload
            else:
                catalog = {
                    "error": "device.catalog did not succeed",
                    "envelope": reply.envelope,
                    "payload": reply.payload,
                }
        except (MailboxError, ValueError) as exc:
            catalog = {"error": str(exc)}
        live_catalog = json.dumps(catalog, ensure_ascii=False, indent=2)
        return (
            "Read neocscp://operator-guide and neocscp://machine-catalog first. "
            "Treat the live catalog below as authoritative for this running machine: "
            "use only device keys, target keys, operation names, and virtual-key values it documents. "
            "Do not assume a machine family, device layout, or key set from a prior session. "
            "Use device_describe for a selected catalog device, then make a small control_key action "
            "with a key documented for this machine. Call observe_screenshot after the action and "
            "inspect its metadata and PNG image. Before debugger operations, read "
            "neocscp://debugger-reference for live arguments. Inspect media_slots or media_state "
            "before assuming media is mounted.\n\n"
            "Live catalog returned by device.catalog:\n```json\n"
            f"{live_catalog}\n```"
        )

    for command in COMMANDS:
        _build_tool(server, mailbox, command)

    hook_manager = HookManager(mailbox)

    async def debugger_frame_signature() -> str:
        try:
            return json.dumps(await hook_manager.frame_signature(), ensure_ascii=False, indent=2)
        except (HookError, MailboxError, ValueError) as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False, indent=2)

    server.tool(
        name="debugger_frame_signature",
        description="Return the live presented-frame SHA-256, dimensions, and 8x8 average-hash feature.",
    )(debugger_frame_signature)

    async def debugger_hook_register(
        condition: Annotated[str, Field(description="break_hit, text_match, frame_hash, or image_feature")],
        criteria: Annotated[dict[str, Any], Field(description="Condition object; see docs/DEBUGGING.md")],
        once: Annotated[bool, Field(description="Stop after the first match when true.")] = True,
        poll_interval_ms: Annotated[int, Field(description="Observation poll interval from 100 to 10000 ms.")] = 1000,
        throttle_ms: Annotated[int, Field(description="Minimum interval between notifications; repeated values are coalesced.")] = 1000,
        stable_for_ms: Annotated[int, Field(description="Required continuous match duration for observation conditions.")] = 0,
        ctx: Context = None,
    ) -> str:
        async def notify(message: str) -> None:
            await ctx.info(message)

        try:
            hook = await hook_manager.register(
                condition,
                criteria,
                once=once,
                poll_interval_ms=poll_interval_ms,
                throttle_ms=throttle_ms,
                stable_for_ms=stable_for_ms,
                notify=notify,
            )
            return json.dumps(
                {"hook_id": hook.hook_id, "condition": hook.condition, "once": hook.once, "state": hook.state},
                ensure_ascii=False,
                indent=2,
            )
        except (HookError, MailboxError, ValueError) as exc:
            return json.dumps({"error": str(exc)}, ensure_ascii=False, indent=2)

    server.tool(
        name="debugger_hook_register",
        description="Register a breakpoint or polled observation hook; matches arrive as MCP info notifications.",
    )(debugger_hook_register)

    async def debugger_hook_list() -> str:
        return json.dumps(hook_manager.list_hooks(), ensure_ascii=False, indent=2)

    server.tool(name="debugger_hook_list", description="List active and recently fired debugger hooks.")(debugger_hook_list)

    async def debugger_hook_remove(
        hook_id: Annotated[str, Field(description="Hook identifier returned by debugger_hook_register.")],
    ) -> str:
        return json.dumps(await hook_manager.remove(hook_id), ensure_ascii=False, indent=2)

    server.tool(name="debugger_hook_remove", description="Remove one debugger hook and clear its owned breakpoint.")(debugger_hook_remove)

    async def debugger_wait(
        condition: Annotated[str, Field(description="break_hit, text_match, frame_hash, or image_feature")],
        criteria: Annotated[dict[str, Any], Field(description="Same condition object accepted by debugger_hook_register.")],
        timeout_seconds: Annotated[float, Field(description="Timeout from 0.1 to 3600 seconds.")] = 15.0,
        poll_interval_ms: Annotated[int, Field(description="Observation poll interval from 100 to 10000 ms.")] = 1000,
        stable_for_ms: Annotated[int, Field(description="Required continuous match duration for observation conditions.")] = 0,
        ctx: Context = None,
    ) -> str:
        async def notify(message: str) -> None:
            await ctx.info(message)

        try:
            result = await hook_manager.wait(
                condition,
                criteria,
                timeout_seconds=timeout_seconds,
                poll_interval_ms=poll_interval_ms,
                stable_for_ms=stable_for_ms,
                notify=notify,
            )
            return json.dumps(result, ensure_ascii=False, indent=2)
        except (HookError, MailboxError, ValueError) as exc:
            return json.dumps({"status": "error", "error": str(exc)}, ensure_ascii=False, indent=2)

    server.tool(
        name="debugger_wait",
        description="Block until the same breakpoint or observation condition matches, or return a timeout result.",
    )(debugger_wait)

    # A bounded generic entry point keeps the wrapper useful for mailbox topics
    # not yet given their own named tool without accepting arbitrary commands.
    async def mailbox_command(
        command: Annotated[str, Field(description="One supported mailbox topic from the documented command catalog.")],
        payload: Annotated[
            dict[str, Any] | None,
            Field(description="Flat JSON object of command arguments; omit when none are needed."),
        ] = None,
    ):
        if command not in COMMANDS:
            return "Unsupported command. Use one of the specific registered tools."
        try:
            reply = await asyncio.to_thread(mailbox.request, command, payload or {})
        except (MailboxError, ValueError) as exc:
            return f"Mailbox request failed: {exc}"
        result: list[Any] = [_pretty_reply(reply)]
        if command in {"observe.screenshot", "observe.shell.screenshot"}:
            image_path = mailbox.image_for_reply(reply)
            if image_path is not None:
                result.append(Image(path=image_path))
        return result if len(result) > 1 else result[0]

    server.tool(
        name="mailbox_command",
        description="Send one documented mailbox topic by its dotted name; prefer the dedicated command tool when available.",
    )(mailbox_command)
    return server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="NeoCSCP local mailbox MCP server (stdio transport)")
    parser.add_argument("--mailbox-dir", required=True, help="Mailbox directory used by the running NeoCSCP process")
    parser.add_argument("--timeout", type=float, default=12.0, help="Seconds to wait for each mailbox reply")
    parser.add_argument("--poll-interval", type=float, default=0.05, help="Seconds between mailbox reply checks")
    args = parser.parse_args(argv)
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    mailbox = MailboxClient(args.mailbox_dir, timeout=args.timeout, poll_interval=args.poll_interval)
    server = create_server(mailbox)
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
