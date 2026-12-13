import json
import threading
import time
from pathlib import Path

import pytest

from neocscp_mcp.mailbox import MailboxClient, MailboxError, MailboxReply


def make_spool(root: Path) -> None:
    (root / "inbox").mkdir(parents=True)
    (root / "outbox" / "artifacts").mkdir(parents=True)
    (root / "inbox" / "commands.jsonl").touch()
    (root / "outbox" / "replies.jsonl").touch()


def test_request_uses_json_string_payload_and_matches_reply(tmp_path: Path) -> None:
    make_spool(tmp_path)
    client = MailboxClient(tmp_path, timeout=2, poll_interval=0.01)

    def fake_emulator() -> None:
        command_file = tmp_path / "inbox" / "commands.jsonl"
        deadline = time.monotonic() + 1
        while time.monotonic() < deadline:
            lines = command_file.read_text(encoding="utf-8").splitlines()
            if lines:
                request = json.loads(lines[-1])
                payload = json.loads(request["payload"])
                assert payload == {"action": "tap", "virtual_key": "VK_A"}
                reply = {
                    "request_id": request["request_id"],
                    "command": "control.key",
                    "is_reply": True,
                    "status": "ok",
                    "payload": json.dumps({"error": None, "virtual_key": "Keyboard.Legacy.VK_A"}),
                }
                with (tmp_path / "outbox" / "replies.jsonl").open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(reply) + "\n")
                return
            time.sleep(0.01)

    worker = threading.Thread(target=fake_emulator)
    worker.start()
    result = client.request("control.key", {"action": "tap", "virtual_key": "VK_A"})
    worker.join(timeout=1)

    assert result.command == "control.key"
    assert result.envelope["status"] == "ok"
    assert result.payload["error"] is None
    assert result.payload["virtual_key"] == "Keyboard.Legacy.VK_A"


def test_missing_spool_fails_with_startup_guidance(tmp_path: Path) -> None:
    client = MailboxClient(tmp_path)
    with pytest.raises(MailboxError, match="--mailbox-dir"):
        client.request("device.catalog")


def test_image_reference_must_stay_inside_artifacts(tmp_path: Path) -> None:
    make_spool(tmp_path)
    artifact = tmp_path / "outbox" / "artifacts" / "scr_1_frame.png"
    artifact.write_bytes(b"PNG")
    client = MailboxClient(tmp_path)

    good = MailboxReply("r1", "observe.screenshot", {}, {"data_ref": {"path": artifact.name}})
    escape = MailboxReply("r2", "observe.screenshot", {}, {"data_ref": {"path": "../../outside.png"}})

    assert client.image_for_reply(good) == artifact.resolve()
    assert client.image_for_reply(escape) is None


def test_payload_must_be_mapping(tmp_path: Path) -> None:
    make_spool(tmp_path)
    client = MailboxClient(tmp_path)
    with pytest.raises(ValueError, match="JSON object"):
        client.request("device.catalog", ["not", "an", "object"])  # type: ignore[arg-type]
