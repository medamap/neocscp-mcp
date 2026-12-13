"""Thin JSONL client for a running NeoCSCP mailbox process."""
from __future__ import annotations

import json
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping


class MailboxError(RuntimeError):
    """Raised when the local mailbox is unavailable or does not answer."""


@dataclass(frozen=True)
class MailboxReply:
    request_id: str
    command: str
    envelope: dict[str, Any]
    payload: Any

    def as_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "command": self.command,
            "envelope": self.envelope,
            "payload": self.payload,
        }


def _decode_payload(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


class MailboxClient:
    """Send mailbox commands and wait for their matching reply line."""

    def __init__(
        self,
        mailbox_dir: str | Path,
        *,
        timeout: float = 12.0,
        poll_interval: float = 0.05,
    ) -> None:
        self.root = Path(mailbox_dir).expanduser().resolve()
        self.inbox = self.root / "inbox" / "commands.jsonl"
        self.replies = self.root / "outbox" / "replies.jsonl"
        self.artifacts = self.root / "outbox" / "artifacts"
        self.timeout = timeout
        self.poll_interval = poll_interval
        self._write_lock = threading.Lock()

    def readiness_error(self) -> str | None:
        missing = [str(path) for path in (self.inbox, self.replies) if not path.is_file()]
        if missing:
            return (
                "NeoCSCP mailbox spools are not ready. Start the target application with "
                "--mailbox-dir <new-session-directory>; missing: " + ", ".join(missing)
            )
        return None

    def request(self, command: str, payload: Mapping[str, Any] | None = None) -> MailboxReply:
        if not isinstance(command, str) or not command or any(ch.isspace() for ch in command):
            raise ValueError("command must be a non-empty mailbox topic without whitespace")
        if payload is None:
            payload = {}
        if not isinstance(payload, Mapping):
            raise ValueError("payload must be a JSON object")
        if any(not isinstance(key, str) for key in payload):
            raise ValueError("payload keys must be strings")

        problem = self.readiness_error()
        if problem:
            raise MailboxError(problem)

        request_id = "mcp-" + uuid.uuid4().hex
        envelope = {
            "request_id": request_id,
            "command": command,
            # NeoCSCP's envelope carries payload as a JSON-encoded string.
            "payload": json.dumps(dict(payload), ensure_ascii=False, separators=(",", ":")),
        }
        line = json.dumps(envelope, ensure_ascii=False, separators=(",", ":")) + "\n"

        # Capture the current end before appending so old replies and startup
        # notifications can never satisfy this request.
        try:
            start_offset = self.replies.stat().st_size
            with self._write_lock:
                with self.inbox.open("a", encoding="utf-8", newline="\n") as stream:
                    stream.write(line)
                    stream.flush()
        except OSError as exc:
            raise MailboxError(f"Unable to append to NeoCSCP mailbox: {exc}") from exc

        deadline = time.monotonic() + self.timeout
        while time.monotonic() < deadline:
            try:
                size = self.replies.stat().st_size
                if size < start_offset:  # tolerate an app-side spool rotation
                    start_offset = 0
                with self.replies.open("rb") as stream:
                    stream.seek(start_offset)
                    while raw_line := stream.readline():
                        start_offset = stream.tell()
                        try:
                            candidate = json.loads(raw_line.decode("utf-8"))
                        except (UnicodeDecodeError, json.JSONDecodeError):
                            # The app may still be appending this line; retry from
                            # its start on the next poll rather than losing it.
                            start_offset -= len(raw_line)
                            break
                        if candidate.get("request_id") != request_id:
                            continue
                        if candidate.get("is_reply") is False:
                            continue
                        return MailboxReply(
                            request_id=request_id,
                            command=command,
                            envelope=candidate,
                            payload=_decode_payload(candidate.get("payload")),
                        )
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise MailboxError(f"Unable to read NeoCSCP mailbox replies: {exc}") from exc
            time.sleep(self.poll_interval)

        raise MailboxError(
            f"Timed out after {self.timeout:g}s waiting for mailbox reply to "
            f"{command} ({request_id}). Check that the target app is still running."
        )

    def image_for_reply(self, reply: MailboxReply) -> Path | None:
        """Resolve the screenshot artifact safely beneath this mailbox's artifacts dir."""
        if not isinstance(reply.payload, dict):
            return None
        data_ref = reply.payload.get("data_ref")
        candidate: Path | None = None
        if isinstance(data_ref, dict) and isinstance(data_ref.get("path"), str):
            ref = Path(data_ref["path"])
            candidate = ref if ref.is_absolute() else self.artifacts / ref
        if candidate is not None:
            resolved = candidate.resolve()
            try:
                resolved.relative_to(self.artifacts.resolve())
            except ValueError:
                return None
            if resolved.is_file() and resolved.suffix.lower() == ".png":
                return resolved
        return None
