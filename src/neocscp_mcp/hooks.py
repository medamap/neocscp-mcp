"""MCP-side debugger hooks built on mailbox events and observe polling."""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

from .frames import FrameError, FrameSignature, feature_distance, signature_from_path
from .mailbox import MailboxClient, MailboxReply


BREAK_KINDS = frozenset({"bp", "rbp", "wbp", "ibp", "obp"})
CONDITIONS = frozenset({"break_hit", "text_match", "frame_hash", "image_feature"})
_HEX_64 = re.compile(r"^[0-9a-fA-F]{16}$")


class HookError(RuntimeError):
    """Raised when a hook cannot be registered or observed."""


def _decode_payload(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def _json_fingerprint(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _validate(condition: str, criteria: dict[str, Any]) -> dict[str, Any]:
    if condition not in CONDITIONS:
        raise HookError(f"condition must be one of {', '.join(sorted(CONDITIONS))}")
    if not isinstance(criteria, dict):
        raise HookError("criteria must be a JSON object")
    normalized = dict(criteria)
    if condition == "break_hit":
        kind = normalized.get("kind")
        address = normalized.get("address")
        if kind not in BREAK_KINDS:
            raise HookError(f"break kind must be one of {', '.join(sorted(BREAK_KINDS))}")
        if type(address) is not int or not 0 <= address <= 0xFFFFFFFF:
            raise HookError("break_hit criteria require an integer address in the u32 range")
        for name in ("mask",):
            if name in normalized and (type(normalized[name]) is not int or not 0 <= normalized[name] <= 0xFFFFFFFF):
                raise HookError(f"{name} must be an integer in the u32 range")
        if "check_point" in normalized and type(normalized["check_point"]) is not bool:
            raise HookError("check_point must be a boolean")
        if "device_key" in normalized and not isinstance(normalized["device_key"], str):
            raise HookError("device_key must be a string")
        allowed = {"kind", "address", "mask", "check_point", "device_key"}
        extra = sorted(set(normalized) - allowed)
        if extra:
            raise HookError(f"unsupported break_hit criteria: {', '.join(extra)}")
    elif condition == "text_match":
        contains = normalized.get("contains")
        if not isinstance(contains, str) or not contains:
            raise HookError("text_match criteria require a non-empty contains string")
        if "case_sensitive" in normalized and type(normalized["case_sensitive"]) is not bool:
            raise HookError("case_sensitive must be a boolean")
        extra = sorted(set(normalized) - {"contains", "case_sensitive"})
        if extra:
            raise HookError(f"unsupported text_match criteria: {', '.join(extra)}")
    elif condition == "frame_hash":
        mode = normalized.get("mode", "changed")
        if mode not in {"changed", "equals"}:
            raise HookError("frame_hash mode must be 'changed' or 'equals'")
        normalized["mode"] = mode
        if mode == "equals":
            digest = normalized.get("sha256")
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
                raise HookError("frame_hash mode 'equals' requires a 64-character sha256")
        if mode == "changed" and "since_sha256" in normalized:
            digest = normalized["since_sha256"]
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
                raise HookError("since_sha256 must be a 64-character sha256")
        extra = sorted(set(normalized) - {"mode", "sha256", "since_sha256"})
        if extra:
            raise HookError(f"unsupported frame_hash criteria: {', '.join(extra)}")
    else:  # image_feature
        feature = normalized.get("feature_hash")
        if not isinstance(feature, str) or not _HEX_64.fullmatch(feature):
            raise HookError("image_feature criteria require a 16-character feature_hash from debugger_frame_signature")
        distance = normalized.get("max_distance", 6)
        if type(distance) is not int or not 0 <= distance <= 64:
            raise HookError("max_distance must be an integer between 0 and 64")
        normalized["max_distance"] = distance
        extra = sorted(set(normalized) - {"feature_hash", "max_distance"})
        if extra:
            raise HookError(f"unsupported image_feature criteria: {', '.join(extra)}")
    return normalized


@dataclass
class Hook:
    hook_id: str
    condition: str
    criteria: dict[str, Any]
    once: bool
    poll_interval: float
    throttle_interval: float
    stable_for: float
    notify: Callable[[str], Awaitable[None]] | None = None
    state: str = "active"
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    task: asyncio.Task[None] | None = None
    done: asyncio.Event = field(default_factory=asyncio.Event)
    result: dict[str, Any] | None = None
    error: str | None = None
    event_offset: int = 0
    breakpoint_id: int | None = None
    breakpoint_active: bool = False
    baseline_sha256: str | None = None
    last_sha256: str | None = None
    match_since: float | None = None
    condition_active: bool = False
    last_emit_at: float = float("-inf")
    last_fingerprint: str | None = None
    suppressed_repeats: int = 0
    pending_event: dict[str, Any] | None = None
    pending_fingerprint: str | None = None
    firings: int = 0


_SWIFT_OCR = r'''import Foundation
import Vision
let imagePath = ProcessInfo.processInfo.environment["NEOCSCP_IMAGE_PATH"]!
let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
request.usesLanguageCorrection = true
try VNImageRequestHandler(url: URL(fileURLWithPath: imagePath)).perform([request])
let lines = (request.results ?? []).compactMap { $0.topCandidates(1).first?.string }
print(lines.joined(separator: "\n"))
'''


def _recognize_text(image_path: Path) -> str:
    """OCR a presented frame with macOS Vision or an installed Tesseract."""
    swift = shutil.which("swift") if sys.platform == "darwin" else None
    if swift:
        environment = os.environ.copy()
        environment["NEOCSCP_IMAGE_PATH"] = str(image_path)
        proc = subprocess.run(
            [swift, "-e", _SWIFT_OCR],
            env=environment,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if proc.returncode != 0:
            raise HookError(f"macOS Vision OCR failed: {proc.stderr.strip()[-1000:]}")
        return proc.stdout.strip()
    tesseract = shutil.which("tesseract")
    if tesseract:
        proc = subprocess.run(
            [tesseract, str(image_path), "stdout"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if proc.returncode != 0:
            raise HookError(f"Tesseract OCR failed: {proc.stderr.strip()[-1000:]}")
        return proc.stdout.strip()
    raise HookError("text_match requires macOS Vision or an installed tesseract executable")


def _read_events(path: Path, offset: int) -> tuple[list[dict[str, Any]], int]:
    """Read complete non-reply JSONL events from the shared mailbox reply spool."""
    try:
        size = path.stat().st_size
        if size < offset:
            offset = 0
        events: list[dict[str, Any]] = []
        with path.open("rb") as stream:
            stream.seek(offset)
            while raw := stream.readline():
                if not raw.endswith(b"\n"):
                    break
                offset = stream.tell()
                try:
                    row = json.loads(raw.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if isinstance(row, dict) and row.get("is_reply") is not True:
                    events.append(row)
        return events, offset
    except FileNotFoundError:
        return [], offset
    except OSError as exc:
        raise HookError(f"unable to read mailbox event stream: {exc}") from exc


class HookManager:
    """Registers mailbox event hooks and polled observation conditions."""

    def __init__(self, mailbox: MailboxClient) -> None:
        self.mailbox = mailbox
        self._hooks: dict[str, Hook] = {}

    async def capture_frame(self) -> tuple[Path, FrameSignature]:
        reply = await asyncio.to_thread(self.mailbox.request, "observe.screenshot", {})
        if reply.envelope.get("status") != "ok":
            raise HookError(f"observe.screenshot returned status {reply.envelope.get('status')!r}")
        path = self.mailbox.image_for_reply(reply)
        if path is None:
            raise HookError("observe.screenshot returned no safe presented-frame PNG artifact")
        try:
            signature = await asyncio.to_thread(signature_from_path, path)
        except FrameError as exc:
            raise HookError(str(exc)) from exc
        return path, signature

    async def frame_signature(self) -> dict[str, Any]:
        _path, signature = await self.capture_frame()
        return signature.as_dict()

    async def register(
        self,
        condition: str,
        criteria: dict[str, Any],
        *,
        once: bool = True,
        poll_interval_ms: int = 1000,
        throttle_ms: int = 1000,
        stable_for_ms: int = 0,
        notify: Callable[[str], Awaitable[None]] | None = None,
    ) -> Hook:
        normalized = _validate(condition, criteria)
        if type(once) is not bool:
            raise HookError("once must be a boolean")
        if type(poll_interval_ms) is not int or not 100 <= poll_interval_ms <= 10_000:
            raise HookError("poll_interval_ms must be an integer between 100 and 10000")
        if type(throttle_ms) is not int or not 0 <= throttle_ms <= 60_000:
            raise HookError("throttle_ms must be an integer between 0 and 60000")
        if type(stable_for_ms) is not int or not 0 <= stable_for_ms <= 600_000:
            raise HookError("stable_for_ms must be an integer between 0 and 600000")

        hook = Hook(
            hook_id="hook-" + uuid.uuid4().hex[:12],
            condition=condition,
            criteria=normalized,
            once=once,
            poll_interval=poll_interval_ms / 1000,
            throttle_interval=throttle_ms / 1000,
            stable_for=stable_for_ms / 1000,
            notify=notify,
        )
        if condition == "break_hit":
            try:
                hook.event_offset = self.mailbox.replies.stat().st_size
            except OSError:
                hook.event_offset = 0
            payload = {
                key: normalized[key]
                for key in ("kind", "address", "mask", "check_point", "device_key")
                if key in normalized
            }
            reply = await asyncio.to_thread(self.mailbox.request, "debugger.break.set", payload)
            if reply.envelope.get("status") != "ok":
                raise HookError(f"debugger.break.set returned status {reply.envelope.get('status')!r}")
            body = reply.payload if isinstance(reply.payload, dict) else {}
            if body.get("error"):
                raise HookError(f"debugger.break.set failed: {body['error']}")
            breakpoint_id = body.get("id")
            if type(breakpoint_id) is int:
                hook.breakpoint_id = breakpoint_id
                hook.breakpoint_active = True
        elif condition == "frame_hash" and normalized["mode"] == "changed":
            baseline = normalized.get("since_sha256")
            if baseline:
                hook.baseline_sha256 = str(baseline).lower()
            else:
                _path, signature = await self.capture_frame()
                hook.baseline_sha256 = signature.sha256
            hook.last_sha256 = hook.baseline_sha256

        self._hooks[hook.hook_id] = hook
        target = self._run_break_hook if condition == "break_hit" else self._run_observation_hook
        hook.task = asyncio.create_task(target(hook), name=f"neocscp-{hook.hook_id}")
        return hook

    async def wait(
        self,
        condition: str,
        criteria: dict[str, Any],
        *,
        timeout_seconds: float,
        poll_interval_ms: int = 1000,
        stable_for_ms: int = 0,
        notify: Callable[[str], Awaitable[None]] | None = None,
    ) -> dict[str, Any]:
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
            raise HookError("timeout_seconds must be a number")
        if not 0.1 <= float(timeout_seconds) <= 3600:
            raise HookError("timeout_seconds must be between 0.1 and 3600")
        hook = await self.register(
            condition,
            criteria,
            once=True,
            poll_interval_ms=poll_interval_ms,
            throttle_ms=0,
            stable_for_ms=stable_for_ms,
            notify=notify,
        )
        try:
            await asyncio.wait_for(hook.done.wait(), timeout=float(timeout_seconds))
            if hook.result is not None:
                return {"status": "matched", "event": hook.result}
            return {"status": "error", "hook_id": hook.hook_id, "error": hook.error or "hook ended without a result"}
        except asyncio.TimeoutError:
            return {
                "status": "timeout",
                "hook_id": hook.hook_id,
                "condition": condition,
                "timeout_seconds": float(timeout_seconds),
            }
        finally:
            await self.remove(hook.hook_id)

    def list_hooks(self) -> list[dict[str, Any]]:
        return [
            {
                "hook_id": hook.hook_id,
                "condition": hook.condition,
                "criteria": hook.criteria,
                "once": hook.once,
                "state": hook.state,
                "firings": hook.firings,
                "created_at": hook.created_at,
                "error": hook.error,
            }
            for hook in self._hooks.values()
        ]

    async def remove(self, hook_id: str) -> dict[str, Any]:
        hook = self._hooks.get(hook_id)
        if hook is None:
            return {"removed": False, "hook_id": hook_id, "reason": "not_found"}
        if hook.task is not None and hook.task is not asyncio.current_task() and not hook.task.done():
            hook.task.cancel()
            try:
                await hook.task
            except asyncio.CancelledError:
                pass
        cleared = await self._clear_breakpoint(hook)
        hook.state = "removed"
        hook.done.set()
        self._hooks.pop(hook_id, None)
        return {"removed": True, "hook_id": hook_id, "breakpoint_cleared": cleared}

    async def _clear_breakpoint(self, hook: Hook) -> bool:
        if not hook.breakpoint_active or hook.breakpoint_id is None:
            return False
        payload: dict[str, Any] = {"kind": hook.criteria["kind"], "id": hook.breakpoint_id}
        if "device_key" in hook.criteria:
            payload["device_key"] = hook.criteria["device_key"]
        try:
            reply = await asyncio.to_thread(self.mailbox.request, "debugger.break.clear", payload)
            cleared = reply.envelope.get("status") == "ok" and not (
                isinstance(reply.payload, dict) and reply.payload.get("error")
            )
        except Exception:
            cleared = False
        if cleared:
            hook.breakpoint_active = False
        return cleared

    async def _publish(self, hook: Hook, detail: dict[str, Any], fingerprint_value: Any) -> bool:
        fingerprint = _json_fingerprint(fingerprint_value)
        now = time.monotonic()
        if hook.last_fingerprint == fingerprint and now - hook.last_emit_at < hook.throttle_interval:
            hook.suppressed_repeats += 1
            hook.pending_event = detail
            hook.pending_fingerprint = fingerprint
            return False
        if now - hook.last_emit_at < hook.throttle_interval:
            hook.suppressed_repeats += 1
            hook.pending_event = detail
            hook.pending_fingerprint = fingerprint
            return False
        await self._deliver(hook, detail, fingerprint)
        return True

    async def _deliver(self, hook: Hook, detail: dict[str, Any], fingerprint: str) -> None:
        event = {
            "hook_id": hook.hook_id,
            "condition": hook.condition,
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "detail": detail,
            "coalesced_repeats": hook.suppressed_repeats,
        }
        hook.suppressed_repeats = 0
        hook.pending_event = None
        hook.pending_fingerprint = None
        hook.last_emit_at = time.monotonic()
        hook.last_fingerprint = fingerprint
        hook.firings += 1
        hook.result = event
        if hook.once:
            hook.state = "fired"
            hook.done.set()
        if hook.notify is not None:
            try:
                await hook.notify("NEOCSCP_HOOK_EVENT " + json.dumps(event, ensure_ascii=False))
            except Exception as exc:
                # The returned wait result remains authoritative if a client no longer accepts notifications.
                hook.error = f"notification delivery failed: {exc}"

    async def _flush_pending(self, hook: Hook) -> None:
        if hook.pending_event is None:
            return
        if time.monotonic() - hook.last_emit_at < hook.throttle_interval:
            return
        detail = hook.pending_event
        fingerprint = hook.pending_fingerprint or _json_fingerprint(detail)
        await self._deliver(hook, detail, fingerprint)

    async def _run_break_hook(self, hook: Hook) -> None:
        try:
            while hook.state == "active":
                events, hook.event_offset = await asyncio.to_thread(
                    _read_events, self.mailbox.replies, hook.event_offset
                )
                for row in events:
                    if row.get("command") != "debugger.break_hit":
                        continue
                    payload = _decode_payload(row.get("payload"))
                    if not isinstance(payload, dict):
                        continue
                    if payload.get("kind") != hook.criteria["kind"]:
                        continue
                    if payload.get("address") != hook.criteria["address"]:
                        continue
                    if hook.criteria.get("device_key") and payload.get("device_key") != hook.criteria["device_key"]:
                        continue
                    detail = {"break_hit": payload}
                    try:
                        register_payload: dict[str, Any] = {}
                        if payload.get("device_key"):
                            register_payload["device_key"] = payload["device_key"]
                        register_reply = await asyncio.to_thread(
                            self.mailbox.request, "debugger.registers", register_payload
                        )
                        detail["register_snapshot"] = register_reply.payload
                        detail["register_status"] = register_reply.envelope.get("status")
                    except Exception as exc:
                        detail["register_snapshot_error"] = str(exc)
                    if hook.once:
                        detail["breakpoint_cleared"] = await self._clear_breakpoint(hook)
                    sent = await self._publish(hook, detail, payload)
                    if hook.once and sent:
                        return
                await self._flush_pending(hook)
                await asyncio.sleep(hook.poll_interval)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self._fail(hook, str(exc))

    async def _capture_observation(self, hook: Hook) -> tuple[bool, Any, dict[str, Any]]:
        image_path, frame = await self.capture_frame()
        if hook.condition == "frame_hash":
            mode = hook.criteria["mode"]
            if mode == "equals":
                matched = frame.sha256.lower() == hook.criteria["sha256"].lower()
            else:
                matched = frame.sha256.lower() != (hook.last_sha256 or "").lower()
                hook.last_sha256 = frame.sha256
                if matched and not hook.once:
                    hook.baseline_sha256 = frame.sha256
            return matched, frame.sha256, {"frame": frame.as_dict(), "mode": mode}
        if hook.condition == "image_feature":
            expected = hook.criteria["feature_hash"].lower()
            distance = feature_distance(frame.feature_hash, expected)
            matched = distance <= hook.criteria["max_distance"]
            return matched, frame.feature_hash, {
                "frame": frame.as_dict(),
                "expected_feature_hash": expected,
                "hamming_distance": distance,
                "max_distance": hook.criteria["max_distance"],
            }
        text = await asyncio.to_thread(_recognize_text, image_path)
        expected_text = hook.criteria["contains"]
        haystack = text if hook.criteria.get("case_sensitive", False) else text.casefold()
        needle = expected_text if hook.criteria.get("case_sensitive", False) else expected_text.casefold()
        matched = needle in haystack
        return matched, text, {"text": text, "contains": expected_text, "matched": matched, "frame": frame.as_dict()}

    async def _run_observation_hook(self, hook: Hook) -> None:
        try:
            while hook.state == "active":
                matched, value, detail = await self._capture_observation(hook)
                now = time.monotonic()
                if matched:
                    if hook.match_since is None:
                        hook.match_since = now
                    stable = now - hook.match_since >= hook.stable_for
                    if stable and not hook.condition_active:
                        sent = await self._publish(hook, detail, value)
                        if sent:
                            hook.condition_active = True
                            if hook.once:
                                return
                else:
                    hook.match_since = None
                    hook.condition_active = False
                await self._flush_pending(hook)
                await asyncio.sleep(hook.poll_interval)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self._fail(hook, str(exc))

    async def _fail(self, hook: Hook, message: str) -> None:
        hook.error = message
        hook.state = "error"
        hook.result = {"hook_id": hook.hook_id, "condition": hook.condition, "error": message}
        hook.done.set()
        if hook.notify is not None:
            try:
                await hook.notify("NEOCSCP_HOOK_ERROR " + json.dumps(hook.result, ensure_ascii=False))
            except Exception:
                pass
