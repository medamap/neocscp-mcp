from pathlib import Path

from neocscp_mcp.mailbox import MailboxClient
from neocscp_mcp.server import COMMANDS, create_server


def test_server_advertises_mailbox_topics_and_context(tmp_path: Path) -> None:
    server = create_server(MailboxClient(tmp_path))
    tool_names = {tool.name for tool in server._tool_manager.list_tools()}
    assert {topic.replace(".", "_") for topic in COMMANDS} <= tool_names
    assert "mailbox_command" in tool_names

    resources = server._resource_manager.list_resources()
    resource_uris = {str(resource.uri) for resource in resources}
    assert "neocscp://machine-catalog" in resource_uris
    assert "neocscp://operator-guide" in resource_uris

    prompts = server._prompt_manager.list_prompts()
    assert "operate_x1_family" in {prompt.name for prompt in prompts}
