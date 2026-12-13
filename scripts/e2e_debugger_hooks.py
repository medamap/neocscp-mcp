#!/usr/bin/env python3
"""Live MCP acceptance test for x1turbo debugger hooks and waits on macOS."""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import re
import subprocess
import sys
import time
import traceback
import uuid
from pathlib import Path
from typing import Any

from mcp import types
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from pydantic import AnyUrl

REPO = Path(__file__).resolve().parents[1]
ALLOWLIST_SRC = Path.home() / "Library/Application Support/DokuLabo/dialog-allowlist/src"
ALLOWLIST_REQUESTS = Path.home() / "Library/Application Support/DokuLabo/dialog-allowlist/requests"
REQUIRED_X1_FILES = ("FNT0816.X1", "FNT0808.X1", "FNT1616.X1", "IPLROM.X1T")
HOOK_EVENT_PREFIX = "NEOCSCP_HOOK_EVENT "
HOOK_ERROR_PREFIX = "NEOCSCP_HOOK_ERROR "


def text_blocks(result: Any) -> list[str]:
    return [item.text for item in result.content if getattr(item, "type", None) == "text"]


def parse_tool_result(result: Any) -> dict[str, Any]:
    if getattr(result, "isError", False):
        raise AssertionError("MCP returned an error result: " + " | ".join(text_blocks(result)))
    texts = text_blocks(result)
    if not texts:
        raise AssertionError("MCP tool returned no text content")
    try:
        return json.loads(texts[0])
    except json.JSONDecodeError as exc:
        raise AssertionError(f"MCP tool returned a non-JSON error: {texts[0]}") from exc


def assert_mailbox_ok(result: dict[str, Any], label: str) -> None:
    envelope = result.get("envelope", {})
    payload = result.get("payload", {})
    if envelope.get("status") != "ok" or (isinstance(payload, dict) and payload.get("error")):
        raise AssertionError(f"{label} failed: {json.dumps(result, ensure_ascii=False)[:800]}")


def find_debugger_section(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict):
        if isinstance(value.get("debugger"), dict):
            return value["debugger"]
        for child in value.values():
            found = find_debugger_section(child)
            if found is not None:
                return found
    elif isinstance(value, list):
        for child in value:
            found = find_debugger_section(child)
            if found is not None:
                return found
    return None


def catalog_command_names(section: dict[str, Any]) -> list[str]:
    raw = section.get("commands") or section.get("command") or []
    return [item.get("name") if isinstance(item, dict) else str(item) for item in raw]


def catalog_break_kinds(section: dict[str, Any]) -> list[str]:
    raw = section.get("break_kinds") or section.get("breakKinds") or section.get("breakpoints") or []
    names = []
    for item in raw:
        names.append(item.get("kind") or item.get("name") if isinstance(item, dict) else str(item))
    return [name for name in names if name]


async def run_client(mailbox_dir: Path, run_dir: Path) -> dict[str, Any]:
    notifications: list[dict[str, Any]] = []
    notification_event = asyncio.Event()

    async def on_logging(params: types.LoggingMessageNotificationParams) -> None:
        notifications.append({
            "level": str(params.level),
            "logger": params.logger,
            "data": params.data,
        })
        notification_event.set()

    async def wait_hook_event(session: ClientSession, timeout: float, hook_id: str | None = None) -> dict[str, Any]:
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            notification_event.clear()
            for item in notifications:
                data = item.get("data")
                if isinstance(data, str) and data.startswith(HOOK_EVENT_PREFIX):
                    event = json.loads(data[len(HOOK_EVENT_PREFIX):])
                    if hook_id is None or event.get("hook_id") == hook_id:
                        return event
                elif isinstance(data, str) and data.startswith(HOOK_ERROR_PREFIX):
                    event = json.loads(data[len(HOOK_ERROR_PREFIX):])
                    if hook_id is None or event.get("hook_id") == hook_id:
                        raise RuntimeError(f"hook reported an error: {event!r}")
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                hook_state = await invoke(session, "debugger_hook_list")
                raise TimeoutError(
                    f"no hook notification within {timeout}s; received={notifications!r}; hook_state={hook_state!r}"
                )
            try:
                await asyncio.wait_for(notification_event.wait(), timeout=remaining)
            except asyncio.TimeoutError as exc:
                hook_state = await invoke(session, "debugger_hook_list")
                raise TimeoutError(
                    f"no hook notification within {timeout}s; received={notifications!r}; hook_state={hook_state!r}"
                ) from exc

    async def invoke(session: ClientSession, tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        return parse_tool_result(await session.call_tool(tool, arguments or {}))

    python = REPO / ".venv" / "bin" / "python"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    params = StdioServerParameters(
        command=str(python),
        args=["-m", "neocscp_mcp", "--mailbox-dir", str(mailbox_dir), "--timeout", "20"],
        env=env,
        cwd=str(REPO),
    )
    result: dict[str, Any] = {"checks": [], "notifications": notifications}

    def check(name: str, passed: bool, detail: Any = "") -> None:
        result["checks"].append({"name": name, "ok": bool(passed), "detail": str(detail)[:1500]})
        if not passed:
            raise AssertionError(f"{name} failed: {detail}")

    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream, logging_callback=on_logging) as session:
            await session.initialize()
            tool_list = await session.list_tools()
            tool_names = {tool.name for tool in tool_list.tools}
            check("debugger and hook tools advertised", {
                "debugger_status", "debugger_break_set", "debugger_register_write",
                "debugger_hook_register", "debugger_hook_list", "debugger_hook_remove",
                "debugger_wait", "debugger_frame_signature",
            } <= tool_names, sorted(tool_names))

            resources = await session.list_resources()
            resource_uris = {str(resource.uri) for resource in resources.resources}
            check("live debugger reference advertised", "neocscp://debugger-reference" in resource_uris, resource_uris)
            ref = await session.read_resource(AnyUrl("neocscp://debugger-reference"))
            ref_text = next((item.text for item in ref.contents if isinstance(item, types.TextResourceContents)), "")
            debugger = json.loads(ref_text)
            command_names = catalog_command_names(debugger)
            break_kinds = catalog_break_kinds(debugger)
            check("debugger reference has 19 commands", len(command_names) == 19, command_names)
            check("debugger reference has five break kinds", len(break_kinds) == 5, break_kinds)
            result["catalog"] = {"command_names": command_names, "break_kinds": break_kinds}

            frame_result = await session.call_tool("observe_screenshot", {"payload": {"scale": "0.25"}})
            frame_metadata = parse_tool_result(frame_result)
            assert_mailbox_ok(frame_metadata, "initial screenshot")
            images = [item for item in frame_result.content if getattr(item, "type", None) == "image"]
            check("initial screenshot image returned", bool(images), frame_metadata)
            frame_path = run_dir / "initial-frame.png"
            frame_bytes = base64.b64decode(images[0].data)
            check("initial frame is PNG", frame_bytes.startswith(b"\x89PNG\r\n\x1a\n"), len(frame_bytes))
            frame_path.write_bytes(frame_bytes)
            from neocscp_mcp.hooks import _recognize_text
            ocr_text = await asyncio.to_thread(_recognize_text, frame_path)
            if not ocr_text.strip():
                # The X1 text prompt may not be painted until it receives a key.
                for key in ("VK_A", "VK_RETURN"):
                    key_result = await invoke(session, "control_key", {"payload": {"action": "tap", "virtual_key": key}})
                    assert_mailbox_ok(key_result, f"control key {key}")
                    await asyncio.sleep(0.6)
                    frame_result = await session.call_tool("observe_screenshot", {"payload": {"scale": "0.25"}})
                    frame_metadata = parse_tool_result(frame_result)
                    image = next(item for item in frame_result.content if getattr(item, "type", None) == "image")
                    frame_bytes = base64.b64decode(image.data)
                    frame_path.write_bytes(frame_bytes)
                    ocr_text = await asyncio.to_thread(_recognize_text, frame_path)
                    if ocr_text.strip():
                        break
            halt_for_text = await invoke(session, "debugger_halt")
            assert_mailbox_ok(halt_for_text, "halt on a stable OCR frame")
            frame_result = await session.call_tool("observe_screenshot", {"payload": {"scale": "0.25"}})
            frame_metadata = parse_tool_result(frame_result)
            assert_mailbox_ok(frame_metadata, "stable OCR screenshot")
            image = next(item for item in frame_result.content if getattr(item, "type", None) == "image")
            frame_bytes = base64.b64decode(image.data)
            frame_path.write_bytes(frame_bytes)
            ocr_text = await asyncio.to_thread(_recognize_text, frame_path)
            result["ocr_text"] = ocr_text[:1000]
            words = re.findall(r"[A-Za-z0-9][A-Za-z0-9_-]*", ocr_text)
            check("presented frame contains OCR text for match hook", bool(words), ocr_text[:500])
            text_target = max(words, key=len)
            result["text_match_target"] = text_target
            text_hook = parse_tool_result(await session.call_tool("debugger_hook_register", {
                "condition": "text_match",
                "criteria": {"contains": text_target, "case_sensitive": False},
                "once": True,
                "poll_interval_ms": 250,
                "throttle_ms": 0,
            }))
            text_hook_id = text_hook.get("hook_id")
            check("text hook registered", bool(text_hook_id), text_hook)
            text_event = await wait_hook_event(session, 30, text_hook_id)
            check("text match hook notification", text_event.get("condition") == "text_match", text_event)
            result["text_hook_event"] = text_event

            signature = await invoke(session, "debugger_frame_signature")
            feature_hash = signature.get("feature_hash")
            check("frame feature signature available", isinstance(feature_hash, str) and len(feature_hash) == 16, signature)
            feature_hook = parse_tool_result(await session.call_tool("debugger_hook_register", {
                "condition": "image_feature",
                "criteria": {"feature_hash": feature_hash, "max_distance": 0},
                "once": True,
                "poll_interval_ms": 250,
                "throttle_ms": 0,
            }))
            feature_hook_id = feature_hook.get("hook_id")
            check("image feature hook registered", bool(feature_hook_id), feature_hook)
            feature_event = await wait_hook_event(session, 30, feature_hook_id)
            check("image feature match notification", feature_event.get("condition") == "image_feature", feature_event)
            result["feature_hook_event"] = feature_event

            halt = await invoke(session, "debugger_halt")
            assert_mailbox_ok(halt, "debugger halt")
            write_pc = await invoke(session, "debugger_register_write", {"payload": {"name": "PC", "value": 1344}})
            assert_mailbox_ok(write_pc, "write PC for breakpoint test")
            break_hook = parse_tool_result(await session.call_tool("debugger_hook_register", {
                "condition": "break_hit",
                "criteria": {"kind": "bp", "address": 1344},
                "once": True,
                "poll_interval_ms": 100,
                "throttle_ms": 0,
            }))
            break_hook_id = break_hook.get("hook_id")
            check("break hook registered", bool(break_hook_id), break_hook)
            resume = await invoke(session, "debugger_resume")
            assert_mailbox_ok(resume, "resume to breakpoint")
            break_event = await wait_hook_event(session, 30, break_hook_id)
            detail = break_event.get("detail", {})
            check("break hit notification contains event and registers", (
                break_event.get("condition") == "break_hit"
                and isinstance(detail.get("break_hit"), dict)
                and isinstance(detail.get("register_snapshot"), dict)
            ), detail)
            check("break hook reports expected address", detail.get("break_hit", {}).get("address") == 1344, detail)
            result["break_hook_event"] = break_event

            resume_again = await invoke(session, "debugger_resume")
            assert_mailbox_ok(resume_again, "resume after breakpoint")
            changed_wait_task = asyncio.create_task(session.call_tool("debugger_wait", {
                "condition": "frame_hash",
                "criteria": {"mode": "changed"},
                "timeout_seconds": 8,
                "poll_interval_ms": 100,
            }))
            await asyncio.sleep(0.35)
            reset = await invoke(session, "control_reset")
            assert_mailbox_ok(reset, "reset to change presented frame")
            changed_wait = parse_tool_result(await changed_wait_task)
            check("frame hash wait resolves on change", changed_wait.get("status") == "matched", changed_wait)
            result["changed_wait"] = changed_wait

            await invoke(session, "debugger_halt")
            timeout_wait = parse_tool_result(await session.call_tool("debugger_wait", {
                "condition": "frame_hash",
                "criteria": {"mode": "changed"},
                "timeout_seconds": 1.2,
                "poll_interval_ms": 100,
            }))
            check("unchanged frame wait times out", timeout_wait.get("status") == "timeout", timeout_wait)
            result["timeout_wait"] = timeout_wait

            hook_list = parse_tool_result(await session.call_tool("debugger_hook_list", {}))
            check("hook list is callable", isinstance(hook_list, list), hook_list)
            for hook_id in (text_hook_id, feature_hook_id, break_hook_id):
                if hook_id:
                    removed = parse_tool_result(await session.call_tool("debugger_hook_remove", {"hook_id": hook_id}))
                    check(f"hook removal {hook_id}", removed.get("removed") is True, removed)

    result["mcp_tool_count"] = len(tool_names)
    result["notifications"] = notifications
    return result


def find_persistent_root(app: Path) -> Path | None:
    for parent in app.parents:
        if (parent / "persistent" / "icons" / "exit.png").is_file():
            return parent
    return None


def has_bundle_resources(app: Path) -> bool:
    return any(
        parent.name.endswith(".app")
        and (parent / "Contents" / "Resources" / "icons" / "exit.png").is_file()
        for parent in app.parents
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-binary", required=True, type=Path, help="Path to the x1turbo.app/Contents/MacOS/x1turbo-real executable")
    parser.add_argument("--home-folder", required=True, type=Path, help="Existing x1turbo ROM home; required files are symlinked into an isolated home")
    parser.add_argument("--work-dir", type=Path, default=REPO / ".test-run", help="Ignored directory for fresh home, mailbox, logs, and results")
    parser.add_argument("--allowlist-request-dir", type=Path, default=ALLOWLIST_REQUESTS)
    parser.add_argument("--startup-timeout", type=float, default=20)
    args = parser.parse_args()

    app = args.app_binary.expanduser().resolve()
    rom_home = args.home_folder.expanduser().resolve()
    if not app.is_file() or not os.access(app, os.X_OK):
        parser.error(f"x1turbo executable not found or not executable: {app}")
    if not rom_home.is_dir():
        parser.error(f"x1turbo home folder does not exist: {rom_home}")
    rom_source = rom_home
    missing = [name for name in REQUIRED_X1_FILES if not (rom_source / name).is_file()]
    nested = rom_home / "CommonSourceCodeProject"
    if missing and nested.is_dir():
        rom_source = nested
        missing = [name for name in REQUIRED_X1_FILES if not (rom_source / name).is_file()]
    if missing:
        parser.error(f"home folder is missing required X1 files: {', '.join(missing)}")

    app_bundle = next((parent for parent in app.parents if parent.name.endswith(".app")), None)
    if app_bundle is None or app_bundle.name != "x1turbo.app":
        parser.error(f"expected an executable inside x1turbo.app: {app}")
    app_cwd = find_persistent_root(app)
    if app_cwd is None:
        if not has_bundle_resources(app):
            parser.error("x1turbo.app has no persistent asset root or bundled icon resources")
        app_cwd = args.work_dir.expanduser().resolve()

    run_dir = args.work_dir.expanduser().resolve() / ("tem0399-" + uuid.uuid4().hex[:12])
    mailbox_dir = run_dir / "mailbox"
    home_dir = run_dir / "home"
    config_dir = run_dir / "config"
    home_ini_dir = run_dir / "home-ini"
    for directory in (home_dir, home_dir / "DISK", home_dir / "CART", home_dir / "TAPE", home_dir / "CD", config_dir, home_ini_dir):
        directory.mkdir(parents=True, exist_ok=True)
    for name in REQUIRED_X1_FILES:
        (home_dir / name).symlink_to(rom_source / name)
    home_ini = home_ini_dir / "x1turbo.ini"
    home_ini.write_text(f"[home]\nfolder = {home_dir}\n", encoding="utf-8")
    shell_config = config_dir / "mac.ini"
    shell_config.write_text("", encoding="utf-8")
    log_path = run_dir / "x1turbo.log"
    result_path = run_dir / "e2e-results.json"

    # Write the one-time request and launch immediately so the active watcher can consume it.
    sys.path.insert(0, str(ALLOWLIST_SRC))
    from submit_request import submit
    request_path = submit(
        app="x1turbo.app",
        requester="merci",
        reason="TEM-0399 MCP debugger hooks acceptance E2E",
        request_dir=args.allowlist_request_dir.expanduser(),
        app_path=str(app_bundle),
        purpose="isolated x1turbo mailbox debugger E2E",
        estimated_minutes=6,
        terminate_after_minutes=8,
        on_timeout="notice",
        hard_deadline_minutes=10,
    )

    summary: dict[str, Any] = {
        "ticket": "TEM-0399",
        "app_bundle": str(app_bundle),
        "app_binary": str(app),
        "mailbox_dir": str(mailbox_dir),
        "isolated_home": str(home_dir),
        "allowlist_request": str(request_path),
        "allowlist_app": "x1turbo.app",
        "checks": [],
    }
    with log_path.open("wb") as log:
        process = subprocess.Popen(
            [
                str(app),
                "--mailbox-dir", str(mailbox_dir),
                "--home-ini", str(home_ini),
                "--config", str(shell_config),
                "--machine", "x1turbo",
                "--backend", "coregraphics",
                "--speed", "no-wait",
                "--drive-mode", "free-run",
                "--dialog-threshold", "0",
            ],
            cwd=str(app_cwd),
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    summary["pid"] = process.pid
    try:
        deadline = time.monotonic() + args.startup_timeout
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RuntimeError(f"x1turbo exited during startup (code {process.returncode}): {log_path.read_text(errors='replace')[-4000:]}")
            if (mailbox_dir / "inbox" / "commands.jsonl").is_file() and (mailbox_dir / "outbox" / "replies.jsonl").is_file():
                break
            time.sleep(0.1)
        else:
            raise TimeoutError(f"x1turbo did not create mailbox spools: {log_path}")

        summary.update(asyncio.run(run_client(mailbox_dir, run_dir)))
        summary["overall"] = all(item.get("ok") for item in summary.get("checks", []))
        summary["app_log"] = str(log_path)
        summary["home_ini"] = str(home_ini)
        summary["rom_links"] = {name: str(home_dir / name) for name in REQUIRED_X1_FILES}
    except Exception as exc:
        summary["overall"] = False
        summary["error"] = f"{type(exc).__name__}: {exc}"
        summary["traceback"] = traceback.format_exc()
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        summary["process_returncode"] = process.returncode
        # poll()/wait() reaps this exact child PID; do not spawn a process-list probe.
        summary["process_extinct"] = process.poll() is not None
        summary["app_log"] = str(log_path)
        result_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=2))

    return 0 if summary.get("overall") and summary.get("process_extinct") else 1


if __name__ == "__main__":
    raise SystemExit(main())
