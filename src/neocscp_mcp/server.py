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
from mcp.server.fastmcp import FastMCP, Image

from .mailbox import MailboxClient, MailboxError, MailboxReply


COMMANDS: dict[str, str] = {
    "device.catalog": "Fetch the live machine and device catalog from the running emulator.",
    "device.describe": "Describe one device from the live catalog; payload normally contains device_key.",
    "device.dump": "Read a catalog-declared device region or register; payload normally contains device_key and target_key.",
    "observe.list": "List the targets the running machine can expose for observation.",
    "observe.targets": "Resolve observation targets such as devices or memory areas.",
    "observe.memory": "Read a bounded region of emulator memory.",
    "observe.screenshot": "Capture the latest presented display frame; the tool also returns its PNG image.",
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

_GUIDE = """# Operating a local NeoCSCP session through MCP

1. Start one NeoCSCP machine executable with `--mailbox-dir <fresh-directory>` and a valid `--home-ini <file>`.
2. Point this MCP server at that same mailbox directory. The server communicates with the running process; it does not bundle emulator code or machine data.
3. Read `neocscp://machine-catalog` to see devices reported by the live process. `device_catalog`, `device_describe`, and `device_dump` query that catalog directly.
4. Use `control_*`, `media_*`, and `menu_*` tools as needed. Check replies for both the outer mailbox status and any payload `error` field.
5. Call `observe_screenshot` to receive the PNG for the most recently presented display frame along with its metadata.

Start a new mailbox directory for every emulator session. The macOS `--mailbox-dir` mode is windowless; use an ordinary launch when a visible app window is needed. The home ini must contain a `[home]` section with a `folder` entry pointing to an existing home directory. `observe.tap_audio` reports tap-feedback events, not PCM audio. A PC-8001 hard reset does not take the floppy IPL boot path.

For X1-family key input, `virtual_key` uses names such as `VK_A` or `VK_RETURN`; a successful reply may identify the resolved key as `Keyboard.Legacy.VK_A`. Media paths are passed to the running app and should refer to files accessible on this computer.
"""


def _pretty_reply(reply: MailboxReply) -> str:
    return json.dumps(reply.as_dict(), ensure_ascii=False, indent=2)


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
        if command == "observe.screenshot":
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
            "Read neocscp://operator-guide and neocscp://machine-catalog first. "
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
        "neocscp://operator-guide",
        name="Local operating guide",
        description="Original MCP-side quick guide for starting and operating a mailbox session.",
        mime_type="text/markdown",
    )
    def operator_guide() -> str:
        return _GUIDE

    @server.prompt(
        name="operate_x1_family",
        description="A short MCP workflow for exploring and operating an X1-family session.",
    )
    def operate_x1_family() -> str:
        return (
            "Read neocscp://operator-guide and neocscp://machine-catalog. "
            "Use device_describe with the selected device_key, then send a small "
            "control_key action using a documented virtual_key. Call observe_screenshot "
            "after the action and inspect both the returned metadata and PNG image. "
            "Do not assume media is mounted; inspect media_slots or media_state first."
        )

    for command in COMMANDS:
        _build_tool(server, mailbox, command)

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
        if command == "observe.screenshot":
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
