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
    assert "operate_x1_family" in {prompt.name for prompt in prompts}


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
