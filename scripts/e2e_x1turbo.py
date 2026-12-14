#!/usr/bin/env python3
"""X1-specific live MCP E2E smoke-test fixture for a supplied x1turbo executable."""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from pydantic import AnyUrl
from mcp import types
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


REPO = Path(__file__).resolve().parents[1]
REQUIRED_X1_FILES = ("FNT0816.X1", "FNT0808.X1", "FNT1616.X1", "IPLROM.X1T")


def text_blocks(result: Any) -> list[str]:
    return [item.text for item in result.content if getattr(item, "type", None) == "text"]


def parse_tool_result(result: Any) -> dict[str, Any]:
    texts = text_blocks(result)
    if not texts:
        raise AssertionError("MCP tool returned no text content")
    try:
        return json.loads(texts[0])
    except json.JSONDecodeError as exc:
        raise AssertionError(f"MCP tool returned a non-JSON error: {texts[0]}") from exc


async def run_client(mailbox_dir: Path, run_dir: Path) -> dict[str, Any]:
    python = REPO / ".venv" / "bin" / "python"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO / "src") + os.pathsep + env.get("PYTHONPATH", "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    params = StdioServerParameters(
        command=str(python),
        args=["-m", "neocscp_mcp", "--mailbox-dir", str(mailbox_dir), "--timeout", "15"],
        env=env,
        cwd=str(REPO),
    )
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = {tool.name for tool in tools.tools}
            assert {"device_catalog", "control_key", "observe_screenshot"} <= names

            resources = await session.list_resources()
            uris = {str(resource.uri) for resource in resources.resources}
            assert "neocscp://machine-catalog" in uris

            catalog_resource = await session.read_resource(AnyUrl("neocscp://machine-catalog"))
            catalog_text = next(
                (item.text for item in catalog_resource.contents if isinstance(item, types.TextResourceContents)),
                "",
            )
            catalog = json.loads(catalog_text)
            assert isinstance(catalog, dict), f"invalid live catalog response: {catalog!r}"

            direct_catalog = parse_tool_result(await session.call_tool("device_catalog", {"payload": {}}))
            catalog_payload = direct_catalog.get("payload")
            catalog_payload_error = catalog_payload.get("error") if isinstance(catalog_payload, dict) else None
            catalog_resource_error = catalog.get("error")
            catalog_ok = (
                bool(catalog)
                and not catalog_resource_error
                and direct_catalog["envelope"].get("status") == "ok"
                and not catalog_payload_error
            )

            key_result = parse_tool_result(await session.call_tool(
                "control_key", {"payload": {"action": "tap", "virtual_key": "VK_A"}}
            ))
            assert key_result["envelope"].get("status") == "ok"
            assert not (isinstance(key_result.get("payload"), dict) and key_result["payload"].get("error"))

            frame_result = await session.call_tool("observe_screenshot", {"payload": {"scale": "0.5"}})
            frame_meta = parse_tool_result(frame_result)
            assert frame_meta["envelope"].get("status") == "ok"
            images = [item for item in frame_result.content if getattr(item, "type", None) == "image"]
            assert images, "observe_screenshot did not return an MCP image block"
            png = base64.b64decode(images[0].data)
            assert png.startswith(b"\x89PNG\r\n\x1a\n"), "returned frame is not a PNG"
            output = run_dir / "presented-frame.png"
            output.write_bytes(png)

            return {
                "result": "PASS" if catalog_ok else "BLOCKED",
                "mcp_tools": len(names),
                "machine_catalog_resource_error": catalog_resource_error,
                "catalog_tool_status": direct_catalog["envelope"].get("status"),
                "catalog_tool_status_detail": direct_catalog["envelope"].get("status_detail"),
                "catalog_tool_payload_error": catalog_payload_error,
                "key_tool": "ok",
                "screenshot_tool": "ok",
                "presented_frame_png": str(output),
                "frame_bytes": len(png),
                "frame_dimensions": {
                    "width": frame_meta["payload"].get("width"),
                    "height": frame_meta["payload"].get("height"),
                },
            }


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
    parser.add_argument("--app-binary", required=True, type=Path, help="Path to the X1 fixture executable or x1turbo.app/Contents/MacOS/x1turbo-real")
    parser.add_argument("--home-folder", required=True, type=Path, help="Existing X1 fixture ROM home; required ROM/font files are linked into the temporary test home")
    parser.add_argument("--app-cwd", type=Path, help="Optional persistent asset root for a non-bundled executable")
    parser.add_argument("--work-dir", type=Path, default=REPO / ".test-run", help="Ignored directory for a fresh test session")
    parser.add_argument("--startup-timeout", type=float, default=15.0)
    args = parser.parse_args()
    app = args.app_binary.expanduser().resolve()
    rom_home = args.home_folder.expanduser().resolve()
    if not app.is_file() or not os.access(app, os.X_OK):
        parser.error(f"x1turbo executable not found or not executable: {app}")
    if not rom_home.is_dir():
        parser.error(f"x1turbo home folder does not exist: {rom_home}")
    rom_source = rom_home
    missing = [name for name in REQUIRED_X1_FILES if not (rom_source / name).is_file()]
    nested_rom_source = rom_home / "CommonSourceCodeProject"
    if missing and nested_rom_source.is_dir():
        rom_source = nested_rom_source
        missing = [name for name in REQUIRED_X1_FILES if not (rom_source / name).is_file()]
    if missing:
        parser.error(f"home folder is missing required X1 files: {', '.join(missing)}")

    app_cwd = args.app_cwd.expanduser().resolve() if args.app_cwd else find_persistent_root(app)
    if args.app_cwd and not (app_cwd / "persistent" / "icons" / "exit.png").is_file():
        parser.error(f"--app-cwd has no persistent/icons/exit.png: {app_cwd}")
    if app_cwd is None and not has_bundle_resources(app):
        parser.error("no persistent asset root or app-bundle icons found; pass --app-cwd for a standalone binary")

    run_dir = args.work_dir.expanduser().resolve() / ("tem0393-" + uuid.uuid4().hex[:12])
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
    if app_cwd is None:  # The .app contains its own icons/fonts; keep runtime cwd isolated.
        app_cwd = run_dir

    with log_path.open("wb") as log:
        process = subprocess.Popen(
            [
                str(app),
                "--mailbox-dir", str(mailbox_dir),
                "--home-ini", str(home_ini),
                "--headless",
                "--config", str(shell_config),
                "--machine", "x1turbo",
                "--backend", "coregraphics",
            ],
            cwd=str(app_cwd),
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + args.startup_timeout
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    tail = log_path.read_text(errors="replace")[-4000:]
                    raise RuntimeError(f"x1turbo exited with status {process.returncode}:\n{tail}")
                if (mailbox_dir / "inbox" / "commands.jsonl").is_file() and (mailbox_dir / "outbox" / "replies.jsonl").is_file():
                    break
                time.sleep(0.1)
            else:
                raise TimeoutError(f"x1turbo did not create mailbox spools; see {log_path}")

            summary = asyncio.run(run_client(mailbox_dir, run_dir))
            summary.update({"log": str(log_path), "home_ini": str(home_ini), "app_cwd": str(app_cwd)})
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 0 if summary["result"] == "PASS" else 2
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)


if __name__ == "__main__":
    raise SystemExit(main())
