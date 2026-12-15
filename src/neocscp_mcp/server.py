"""Local stdio MCP server exposing NeoCSCP mailbox operations."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from pydantic import Field
from typing_extensions import Annotated
from mcp.server.fastmcp import Context, FastMCP, Image

from .mailbox import MailboxClient, MailboxError, MailboxReply
from .hooks import HookError, HookManager


from .sessions import NoSessionError, SessionManager, SessionMailbox
from .wizard import LaunchWizard, attach_session as attach_existing_session, elicit_or_return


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
    "control.text_send": "Send ASCII text through the machine's existing frame-paced AutoKey queue; payload requires text.",
    "control.text_status": "Read whether AutoKey text delivery is running and how many key events remain queued.",
    "control.text_stop": "Stop the machine's existing AutoKey text delivery.",
    "control.mouse": "Send a mouse movement or button action.",
    "control.joystick": "Send a joystick input state.",
    "control.reset": "Reset the emulated machine.",
    "control.wait_vblank": "Wait for a vertical-blank boundary; the reply may be deferred.",
    "control.error": "Read the most recent control-operation error details.",
    "media.list": "List media attached to the emulated machine.",
    "media.create": "Create a blank floppy or hard-disk image, optionally mounting it into a drive.",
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

1. Start this MCP server without `--mailbox-dir` for the primary, wizard-driven flow. Read `neocscp://operator-guide` and use the `launch_machine` prompt or tool with the machine name the user requested.
2. The wizard searches actual app bundles under `NEOCSCP_APP_ROOT` and the configured `--app-root`. If it finds multiple variants, choose from its returned choices; it never guesses. If no app root is configured, answer its location question with `wizard_answer`.
3. The wizard reads the app ini's `[home] folder`. If it is missing or empty, answer the home-folder question through `wizard_answer`. If that directory does not exist, the wizard asks for confirmation before creating it.
4. After configuration, the wizard creates a fresh mailbox, launches the selected app with `--mailbox-dir`, `--home-ini`, and `--config`, then verifies a live `device.catalog` reply before binding. A failed catalog check is a failed launch and the child process is stopped.
5. Read `neocscp://machine-catalog` before choosing machine-specific devices, targets, or keys. Use `control_*`, `media_*`, and `menu_*` tools only with identifiers and values supported by the live catalog, and check both the outer mailbox status and any payload `error` field.
For X1 screen text, read the declared `text.characters` target with `device_dump`; use `text.attributes` for the paired attribute plane. These targets are backed by the live Display device's `text_vram` and `attribute_vram` raw regions, not the Z80 CPU's `memory.bus` or the IOBUS's graphics `vram.planes`. Offset 0 follows the current CRTC R12/R13 display start and the 2 KiB window wraps at 0x7ff. Derive columns, rows, and character height from the declared live CRTC registers R1, R6, and R9; do not infer a header or stride by reading raw `devN.state` bytes.
To create a blank disk, call `media_create` with `kind`, an absolute `path`, and (for a floppy) `d88_type` (`0x00` = 2D, `0x10` = 2DD, `0x20` = 2HD); a hard disk also needs `sector_size`, `sectors`, `surfaces`, and `cylinders`. Set `mount=true` and a live media `slot` to insert the new image; an existing path is refused unless `overwrite=true`. Creation does not format the guest filesystem: boot the guest and run its FORMAT utility (for example, Hu-BASIC FORMAT), then verify it with a small program save/load.
6. Read `neocscp://debugger-reference` before debugger operations. Use `debugger_hook_register` or `debugger_wait` for breakpoint and polled screen conditions. Use `observe_screenshot` for the guest display or `observe_shell_screenshot` for a shell-inclusive frame; both return metadata and the matching PNG.
7. `session_status` reports the current binding and `close_session` stops a wizard-launched app. Apps attached with `attach_session` are detached, never terminated by the server. Wizard-launched apps are also stopped when the server exits.

Manual fallback: start an app yourself with a fresh `--mailbox-dir` and a valid `--home-ini`, then call `attach_session` with that mailbox directory. The live catalog must answer before the binding is accepted.

Mailbox control and display mode are independent: use `--windowed` when the visible application shell is needed for a shell-inclusive frame, and use `--headless` only when headless execution is intended. For `control_key` and `control_key_send`, use virtual-key names documented by the live catalog or active machine reference; never infer a key set from another machine. `observe.tap_audio` reports tap-feedback events, not PCM audio. A PC-8001 hard reset does not take the floppy IPL boot path. Media paths are passed to the running app and should refer to files accessible on this computer.
For long strings or programs, use `control_text_send` with an ASCII `text` payload; do not emulate text entry by repeating `control_key`. LF and CRLF are normalized to the guest's CR/Enter. `control_text_status` reports the active AutoKey state and pending FIFO events, and `control_text_stop` uses the core's native stop operation. Sending new text replaces the previous AutoKey queue.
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


def _mailbox_error(exc: Exception) -> str:
    if isinstance(exc, NoSessionError):
        payload = {"status": "no_session", "error_code": "no_session", "message": str(exc)}
    else:
        payload = {"status": "error", "error_code": "mailbox_error", "message": str(exc)}
    return json.dumps(payload, ensure_ascii=False, indent=2)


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


def _build_tool(server: FastMCP, mailbox: SessionMailbox, command: str) -> None:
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
            return _mailbox_error(exc)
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


def create_server(
    mailbox: MailboxClient | None = None,
    *,
    app_root: str | Path | None = None,
    sessions_dir: str | Path | None = None,
    startup_timeout: float = 30.0,
    mailbox_timeout: float = 12.0,
    poll_interval: float = 0.05,
) -> FastMCP:
    session_manager = SessionManager(mailbox)
    dynamic_mailbox = SessionMailbox(session_manager)
    wizard_options: dict[str, Any] = {}
    if sessions_dir is not None:
        wizard_options["sessions_dir"] = sessions_dir
    wizard = LaunchWizard(
        session_manager,
        app_root=app_root,
        startup_timeout=startup_timeout,
        mailbox_timeout=mailbox_timeout,
        poll_interval=poll_interval,
        **wizard_options,
    )

    @asynccontextmanager
    async def lifespan(_server: FastMCP):
        try:
            yield {}
        finally:
            await asyncio.to_thread(session_manager.shutdown)

    server = FastMCP(
        name="NeoCSCP Local Mailbox",
        instructions=(
            "Control a running NeoCSCP emulator through its local file mailbox. "
            "Read neocscp://operator-guide and neocscp://machine-catalog first; read neocscp://debugger-reference before debugger operations. "
            "The catalog is retrieved from the active emulator, not bundled data."
        ),
        log_level="WARNING",
        lifespan=lifespan,
    )

    @server.resource(
        "neocscp://machine-catalog",
        name="Live machine catalog",
        description="Queries device.catalog on the currently running NeoCSCP mailbox session.",
        mime_type="application/json",
    )
    async def machine_catalog() -> str:
        try:
            reply = await asyncio.to_thread(dynamic_mailbox.request, "device.catalog", {})
            return json.dumps(reply.payload, ensure_ascii=False, indent=2)
        except (MailboxError, ValueError) as exc:
            return _mailbox_error(exc)

    @server.resource(
        "neocscp://debugger-reference",
        name="Live debugger reference",
        description="Returns the debugger section from device.catalog on the running application.",
        mime_type="application/json",
    )
    async def debugger_reference() -> str:
        try:
            reply = await asyncio.to_thread(dynamic_mailbox.request, "device.catalog", {})
            if reply.envelope.get("status") != "ok":
                return json.dumps({"error": "device.catalog did not succeed", "envelope": reply.envelope}, ensure_ascii=False, indent=2)
            section = _find_debugger_section(reply.payload)
            if section is None:
                return json.dumps({"error": "live catalog has no debugger section"}, ensure_ascii=False, indent=2)
            return json.dumps(section, ensure_ascii=False, indent=2)
        except (MailboxError, ValueError) as exc:
            return _mailbox_error(exc)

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
            reply = await asyncio.to_thread(dynamic_mailbox.request, "device.catalog", {})
            if reply.envelope.get("status") == "ok":
                catalog: Any = reply.payload
            else:
                catalog = {
                    "error": "device.catalog did not succeed",
                    "envelope": reply.envelope,
                    "payload": reply.payload,
                }
        except (MailboxError, ValueError) as exc:
            catalog = json.loads(_mailbox_error(exc))
        live_catalog = json.dumps(catalog, ensure_ascii=False, indent=2)
        if isinstance(catalog, dict) and catalog.get("status") == "no_session":
            return (
                "No NeoCSCP session is bound. Use launch_machine to discover and start an app, "
                "or attach_session to connect to an already-running app, then read the live catalog."
            )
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
        _build_tool(server, dynamic_mailbox, command)

    @server.prompt(
        name="launch_machine",
        description="Discover, configure, launch, and bind the machine requested by the user.",
    )
    async def launch_machine_prompt(
        machine_name: Annotated[str, Field(description="Requested human-readable machine name, such as PC-8001.")],
    ) -> str:
        return (
            f"Launch {machine_name!r} through the launch_machine tool. Follow every needs_input result "
            "through wizard_answer; do not choose among variants without the user's selection, and do not "
            "create a missing home directory until the wizard asks and the user confirms. Once ready, read "
            "neocscp://machine-catalog and operate only with values from that live catalog."
        )

    async def launch_machine(
        machine_name: Annotated[str, Field(description="Requested machine name, for example PC-8001 or X1turbo.")],
        app_root: Annotated[str | None, Field(description="Optional app-bundle search root for this request.")] = None,
        ctx: Context = None,
    ) -> str:
        result = await asyncio.to_thread(wizard.start, machine_name, app_root=app_root)
        result = await elicit_or_return(result, ctx, wizard)
        return json.dumps(result, ensure_ascii=False, indent=2)

    server.tool(
        name="launch_machine",
        description="Find the requested app, resolve its home-folder configuration, launch it, verify its live catalog, then bind the session.",
    )(launch_machine)

    async def wizard_answer(
        flow_id: Annotated[str, Field(description="flow_id returned by launch_machine or wizard_answer.")],
        answer: Annotated[str | bool, Field(description="Answer the current wizard question; confirm directory creation with true only after user approval.")],
        ctx: Context = None,
    ) -> str:
        result = await asyncio.to_thread(wizard.answer, flow_id, answer)
        result = await elicit_or_return(result, ctx, wizard)
        return json.dumps(result, ensure_ascii=False, indent=2)

    server.tool(
        name="wizard_answer",
        description="Answer the active launch wizard question and continue the same flow.",
    )(wizard_answer)

    async def attach_session_tool(
        mailbox_dir: Annotated[str, Field(description="Mailbox directory of an already-running NeoCSCP app.")],
        machine_name: Annotated[str | None, Field(description="Optional human-readable machine name.")] = None,
        machine_id: Annotated[str | None, Field(description="Optional machine identifier.")] = None,
    ) -> str:
        result = await asyncio.to_thread(
            attach_existing_session,
            session_manager,
            mailbox_dir,
            timeout=mailbox_timeout,
            poll_interval=poll_interval,
            machine_name=machine_name,
            machine_id=machine_id,
        )
        return json.dumps(result, ensure_ascii=False, indent=2)

    server.tool(
        name="attach_session",
        description="Bind an already-running app after verifying its live device.catalog mailbox reply; never terminates that app.",
    )(attach_session_tool)

    async def session_status() -> str:
        return json.dumps(session_manager.status(), ensure_ascii=False, indent=2)

    server.tool(name="session_status", description="Report the bound machine, mailbox directory, app PID, and session origin.")(session_status)

    async def close_session() -> str:
        result = await asyncio.to_thread(session_manager.close_current)
        return json.dumps(result, ensure_ascii=False, indent=2)

    server.tool(name="close_session", description="Stop a wizard-launched app and unbind, or detach from an attached app.")(close_session)

    hook_manager = HookManager(dynamic_mailbox)

    async def debugger_frame_signature() -> str:
        try:
            return json.dumps(await hook_manager.frame_signature(), ensure_ascii=False, indent=2)
        except (HookError, MailboxError, ValueError) as exc:
            return _mailbox_error(exc)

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
            return _mailbox_error(exc)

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
        try:
            result = await hook_manager.remove(hook_id)
            return json.dumps(result, ensure_ascii=False, indent=2)
        except (HookError, MailboxError, ValueError) as exc:
            return _mailbox_error(exc)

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
            return _mailbox_error(exc)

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
            reply = await asyncio.to_thread(dynamic_mailbox.request, command, payload or {})
        except (MailboxError, ValueError) as exc:
            return _mailbox_error(exc)
        result: list[Any] = [_pretty_reply(reply)]
        if command in {"observe.screenshot", "observe.shell.screenshot"}:
            image_path = dynamic_mailbox.image_for_reply(reply)
            if image_path is not None:
                try:
                    result.append(Image(path=image_path))
                except OSError as exc:
                    result.append(f"The screenshot metadata was returned, but its PNG could not be opened: {exc}")
        return result if len(result) > 1 else result[0]

    server.tool(
        name="mailbox_command",
        description="Send one documented mailbox topic by its dotted name; prefer the dedicated command tool when available.",
    )(mailbox_command)
    return server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="NeoCSCP local mailbox MCP server (stdio transport)")
    parser.add_argument("--mailbox-dir", help="Optional mailbox directory for startup-bound mode; omit for the launch wizard")
    parser.add_argument("--app-root", help="Optional app-bundle search root used by launch_machine")
    parser.add_argument("--sessions-dir", help="Directory for fresh wizard-launched mailbox sessions")
    parser.add_argument("--timeout", type=float, default=12.0, help="Seconds to wait for each mailbox reply")
    parser.add_argument("--poll-interval", type=float, default=0.05, help="Seconds between mailbox reply checks")
    parser.add_argument("--startup-timeout", type=float, default=30.0, help="Seconds to wait for wizard app mailbox startup")
    args = parser.parse_args(argv)
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    mailbox = MailboxClient(args.mailbox_dir, timeout=args.timeout, poll_interval=args.poll_interval) if args.mailbox_dir else None
    server = create_server(
        mailbox,
        app_root=args.app_root,
        sessions_dir=args.sessions_dir,
        startup_timeout=args.startup_timeout,
        mailbox_timeout=args.timeout,
        poll_interval=args.poll_interval,
    )
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
