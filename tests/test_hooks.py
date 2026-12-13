import asyncio
import json
from pathlib import Path

import pytest

from neocscp_mcp.hooks import Hook, HookError, HookManager, _read_events, _validate
from neocscp_mcp.mailbox import MailboxReply


class FakeMailbox:
    def __init__(self, replies: Path) -> None:
        self.replies = replies
        self.calls: list[tuple[str, dict]] = []

    def request(self, command: str, payload=None) -> MailboxReply:
        self.calls.append((command, dict(payload or {})))
        body = {
            "debugger.break.set": {"id": 7, "kind": "bp", "address": 0x540},
            "debugger.registers": {"registers": "PC = 0540"},
            "debugger.break.clear": {"cleared": True},
        }.get(command, {})
        return MailboxReply("r", command, {"status": "ok"}, body)

    def image_for_reply(self, reply):
        return None


def test_break_hook_receives_event_registers_and_clears_owned_breakpoint(tmp_path: Path) -> None:
    async def run() -> None:
        replies = tmp_path / "replies.jsonl"
        replies.write_text("", encoding="utf-8")
        mailbox = FakeMailbox(replies)
        manager = HookManager(mailbox)  # type: ignore[arg-type]
        hook = await manager.register(
            "break_hit",
            {"kind": "bp", "address": 0x540},
            once=True,
            poll_interval_ms=100,
            throttle_ms=0,
        )
        event = {
            "command": "debugger.break_hit",
            "is_reply": False,
            "payload": json.dumps({"kind": "bp", "address": 0x540, "pc": 0x540, "device_key": "main"}),
        }
        with replies.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(event) + "\n")
        await asyncio.wait_for(hook.done.wait(), timeout=2)

        assert hook.state == "fired"
        assert hook.result["detail"]["register_snapshot"]["registers"] == "PC = 0540"
        assert hook.result["detail"]["breakpoint_cleared"] is True
        assert ("debugger.break.clear", {"kind": "bp", "id": 7}) in mailbox.calls
        await manager.remove(hook.hook_id)

    asyncio.run(run())


def test_event_reader_skips_replies_and_keeps_incomplete_line(tmp_path: Path) -> None:
    path = tmp_path / "replies.jsonl"
    path.write_text(json.dumps({"is_reply": True, "command": "debugger.status"}) + "\n", encoding="utf-8")
    first = path.stat().st_size
    path.write_text(path.read_text(encoding="utf-8") + '{"command":"debugger.break_hit"', encoding="utf-8")

    events, offset = _read_events(path, 0)

    assert events == []
    assert offset == first

    with path.open("a", encoding="utf-8") as stream:
        stream.write(',"is_reply":false}\n')
    events, new_offset = _read_events(path, offset)

    assert len(events) == 1
    assert events[0]["command"] == "debugger.break_hit"
    assert new_offset == path.stat().st_size


def test_hook_criteria_validation_uses_all_break_kinds_and_rejects_bad_fields() -> None:
    assert _validate("break_hit", {"kind": "obp", "address": 0xFF})["kind"] == "obp"
    with pytest.raises(HookError, match="break kind"):
        _validate("break_hit", {"kind": "unknown", "address": 1})
    with pytest.raises(HookError, match="contains"):
        _validate("text_match", {"contains": ""})
    with pytest.raises(HookError, match="sha256"):
        _validate("frame_hash", {"mode": "equals", "sha256": "short"})


def test_continuous_hook_coalesces_repeated_values_under_throttle(tmp_path: Path) -> None:
    async def run() -> None:
        replies = tmp_path / "replies.jsonl"
        replies.write_text("", encoding="utf-8")
        manager = HookManager(FakeMailbox(replies))  # type: ignore[arg-type]
        notifications: list[dict] = []

        async def notify(message: str) -> None:
            notifications.append(json.loads(message.split(" ", 1)[1]))

        hook = Hook(
            hook_id="hook-throttle-test",
            condition="frame_hash",
            criteria={"mode": "changed"},
            once=False,
            poll_interval=0.1,
            throttle_interval=0.03,
            stable_for=0.0,
            notify=notify,
        )

        assert await manager._publish(hook, {"value": "same"}, "same") is True
        assert await manager._publish(hook, {"value": "same"}, "same") is False
        assert hook.suppressed_repeats == 1

        await asyncio.sleep(0.04)
        await manager._flush_pending(hook)

        assert hook.firings == 2
        assert [event["coalesced_repeats"] for event in notifications] == [0, 1]

    asyncio.run(run())
