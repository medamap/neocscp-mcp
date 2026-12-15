import asyncio
import json
from pathlib import Path

from neocscp_mcp.mailbox import MailboxClient, MailboxReply
from neocscp_mcp.server import COMMANDS, DEBUGGER_COMMANDS, _pretty_reply, create_server


def test_server_advertises_mailbox_topics_and_context(tmp_path: Path) -> None:
    server = create_server(MailboxClient(tmp_path))
    tool_names = {tool.name for tool in server._tool_manager.list_tools()}
    assert {topic.replace(".", "_") for topic in COMMANDS} <= tool_names
    assert len(DEBUGGER_COMMANDS) == 19
    assert "mailbox_command" in tool_names
    assert {
        "debugger_frame_signature",
        "debugger_hook_register",
        "debugger_hook_list",
        "debugger_hook_remove",
        "debugger_wait",
    } <= tool_names

    resources = server._resource_manager.list_resources()
    resource_uris = {str(resource.uri) for resource in resources}
    assert "neocscp://machine-catalog" in resource_uris
    assert "neocscp://debugger-reference" in resource_uris
    assert "neocscp://operator-guide" in resource_uris

    prompts = server._prompt_manager.list_prompts()
    prompt_names = {prompt.name for prompt in prompts}
    assert "operate_machine" in prompt_names
    assert "operate_x1_family" not in prompt_names


def test_media_create_tool_dispatches_payload_and_documents_guest_formatting() -> None:
    class RecordingMailbox:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict]] = []

        def request(self, command: str, payload=None) -> MailboxReply:
            self.calls.append((command, dict(payload or {})))
            return MailboxReply(
                "create-1",
                command,
                {"status": "ok"},
                {"created_path": "/tmp/blank-2hd.d88", "file_size_bytes": 819200},
            )

    mailbox = RecordingMailbox()
    server = create_server(mailbox)  # type: ignore[arg-type]
    payload = {
        "kind": "floppy",
        "path": "/tmp/blank-2hd.d88",
        "d88_type": 32,
        "slot": 1,
        "mount": True,
    }

    async def exercise() -> tuple[object, str]:
        result = await server.call_tool("media_create", {"payload": payload})
        contents = await server.read_resource("neocscp://operator-guide")
        return result, contents[0].content

    result, guide = asyncio.run(exercise())

    assert mailbox.calls == [("media.create", payload)]
    assert "blank-2hd.d88" in str(result)
    assert "media_create" in guide
    assert "FORMAT" in guide


def test_x1_text_guide_uses_declared_targets_and_live_catalog_is_forwarded() -> None:
    catalog = {
        "devices": [
            {
                "device_key": "z80_0",
                "regions": [{"key": "text.characters"}, {"key": "text.attributes"}],
            }
        ]
    }

    class CatalogMailbox:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict]] = []

        def request(self, command: str, payload=None) -> MailboxReply:
            self.calls.append((command, dict(payload or {})))
            return MailboxReply("catalog-1", command, {"status": "ok"}, catalog)

    mailbox = CatalogMailbox()
    server = create_server(mailbox)  # type: ignore[arg-type]

    async def read_resources() -> tuple[dict, str]:
        catalog_contents = await server.read_resource("neocscp://machine-catalog")
        guide_contents = await server.read_resource("neocscp://operator-guide")
        return json.loads(catalog_contents[0].content), guide_contents[0].content

    forwarded_catalog, guide = asyncio.run(read_resources())

    assert mailbox.calls == [("device.catalog", {})]
    assert forwarded_catalog == catalog
    assert "`text.characters`" in guide
    assert "`text.attributes`" in guide
    assert "R12/R13" in guide
    assert "R1, R6, and R9" in guide
    assert "do not infer a header or stride" in guide
    assert "raw `devN.state` bytes" in guide
    assert "Display device's `text_vram` and `attribute_vram` raw regions" in guide
    assert "IOBUS's graphics `vram.planes`" in guide


def test_autokey_text_tools_forward_program_payload_and_document_native_pacing() -> None:
    class RecordingMailbox:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict]] = []

        def request(self, command: str, payload=None) -> MailboxReply:
            self.calls.append((command, dict(payload or {})))
            return MailboxReply("text-1", command, {"status": "ok"}, {"running": True})

    mailbox = RecordingMailbox()
    server = create_server(mailbox)  # type: ignore[arg-type]
    program = '10 PRINT "OK"\n20 END\nRUN\n'

    async def exercise() -> str:
        await server.call_tool("control_text_send", {"payload": {"text": program}})
        await server.call_tool("control_text_status", {"payload": {}})
        await server.call_tool("control_text_stop", {"payload": {}})
        contents = await server.read_resource("neocscp://operator-guide")
        return contents[0].content

    guide = asyncio.run(exercise())

    assert mailbox.calls == [
        ("control.text_send", {"text": program}),
        ("control.text_status", {}),
        ("control.text_stop", {}),
    ]
    assert "control_text_send" in guide
    assert "control_key" in guide
    assert "do not emulate text entry by repeating `control_key`" in guide
    assert "control_text_status" in guide
    assert "control_text_stop" in guide


def test_operate_machine_prompt_uses_live_catalog_and_general_guidance(tmp_path: Path) -> None:
    catalog = {
        "machine": {"name": "TestMachine-42"},
        "devices": [{"device_key": "main", "virtual_keys": ["F13"]}],
    }

    class CatalogMailbox:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict]] = []

        def request(self, command: str, payload=None) -> MailboxReply:
            self.calls.append((command, dict(payload or {})))
            return MailboxReply("catalog-1", command, {"status": "ok"}, catalog)

    mailbox = CatalogMailbox()
    server = create_server(mailbox)  # type: ignore[arg-type]
    messages = asyncio.run(server._prompt_manager.render_prompt("operate_machine"))
    prompt_text = "\n".join(
        item.content.text if hasattr(item.content, "text") else str(item.content)
        for item in messages
    )

    assert mailbox.calls == [("device.catalog", {})]
    assert "TestMachine-42" in prompt_text
    assert "F13" in prompt_text
    assert "live catalog below as authoritative" in prompt_text
    assert "Do not assume a machine family" in prompt_text

    async def read_guide() -> str:
        contents = await server.read_resource("neocscp://operator-guide")
        return contents[0].content

    guide = asyncio.run(read_guide())
    assert "--headless" in guide
    assert "live catalog" in guide
    assert "X1-family" not in guide


def test_raw_read_with_partial_data_remains_a_successful_mcp_result() -> None:
    reply = MailboxReply(
        request_id="r1",
        command="observe.memory",
        envelope={"status": "invalid_argument"},
        payload={"byte_count": 12, "data": "partial-bytes", "error": "range truncated"},
    )

    result = json.loads(_pretty_reply(reply))

    assert result["envelope"]["status"] == "invalid_argument"
    assert result["payload"]["byte_count"] == 12
    assert result["mcp_outcome"] == "partial_success"


def test_shell_screenshot_tool_returns_metadata_and_image_content(tmp_path: Path) -> None:
    from base64 import b64decode

    from mcp.types import ImageContent

    image_bytes = b"shell-frame-png"
    image_path = tmp_path / "shell-frame.png"
    image_path.write_bytes(image_bytes)

    class ShellScreenshotMailbox:
        def request(self, command: str, payload=None) -> MailboxReply:
            assert command == "observe.shell.screenshot"
            assert payload == {}
            return MailboxReply(
                "r1",
                command,
                {"status": "ok"},
                {"frame_width": 1649, "frame_height": 1040},
            )

        def image_for_reply(self, reply: MailboxReply) -> Path:
            assert reply.request_id == "r1"
            return image_path

    server = create_server(ShellScreenshotMailbox())  # type: ignore[arg-type]

    result = asyncio.run(server.call_tool("observe_shell_screenshot", {}))

    assert json.loads(result[0].text)["payload"] == {
        "frame_width": 1649,
        "frame_height": 1040,
    }
    assert isinstance(result[1], ImageContent)
    assert result[1].mimeType == "image/png"
    assert b64decode(result[1].data) == image_bytes


def test_debugger_reference_reads_the_live_catalog_section() -> None:
    expected = {"commands": [{"name": "debugger.status"}], "break_kinds": ["bp"]}

    class CatalogMailbox:
        def request(self, command: str, payload=None) -> MailboxReply:
            assert command == "device.catalog"
            assert payload == {}
            return MailboxReply("r1", command, {"status": "ok"}, {"machine": {"debugger": expected}})

    server = create_server(CatalogMailbox())  # type: ignore[arg-type]

    async def read() -> dict:
        contents = await server.read_resource("neocscp://debugger-reference")
        return json.loads(contents[0].content)

    assert asyncio.run(read()) == expected



def test_unbound_server_registers_launch_and_session_lifecycle_tools(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("NEOCSCP_APP_ROOT", raising=False)
    server = create_server(None, sessions_dir=tmp_path / "sessions")
    tool_names = {tool.name for tool in server._tool_manager.list_tools()}
    assert {"launch_machine", "wizard_answer", "attach_session", "session_status", "close_session"} <= tool_names
    assert "launch_machine" in {prompt.name for prompt in server._prompt_manager.list_prompts()}

    async def call_unbound_tools():
        control = await server.call_tool("control_key", {})
        status = await server.call_tool("session_status", {})
        catalog = await server.read_resource("neocscp://machine-catalog")
        pending = await server.call_tool("launch_machine", {"machine_name": "PC-8001"})
        return control, status, catalog, pending

    control, status, catalog, pending = asyncio.run(call_unbound_tools())

    def tool_text(result):
        blocks = result[0] if isinstance(result, tuple) else result
        return blocks[0].text

    assert json.loads(tool_text(control))["status"] == "no_session"
    assert json.loads(tool_text(status))["status"] == "no_session"
    assert json.loads(catalog[0].content)["status"] == "no_session"
    launch_result = json.loads(tool_text(pending))
    assert launch_result["status"] == "needs_input"
    assert launch_result["input"]["kind"] == "app_root"
