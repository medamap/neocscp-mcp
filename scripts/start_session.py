#!/usr/bin/env python3
"""Start a fresh NeoCSCP mailbox session and print its MCP client config."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from neocscp_mcp.client_config import build_client_config

DEFAULT_SESSIONS_DIR = Path.home() / ".local" / "share" / "neocscp" / "sessions"


def _absolute(path: Path) -> Path:
    return Path(os.path.abspath(os.path.expanduser(os.fspath(path))))


def _stop_process(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


def _wait_for_mailbox(
    process: subprocess.Popen[bytes], mailbox_dir: Path, timeout: float, log_path: Path
) -> None:
    inbox = mailbox_dir / "inbox" / "commands.jsonl"
    replies = mailbox_dir / "outbox" / "replies.jsonl"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        status = process.poll()
        if status is not None:
            tail = log_path.read_text(encoding="utf-8", errors="replace")[-4000:]
            raise RuntimeError(f"NeoCSCP exited with status {status}:\n{tail}")
        if inbox.is_file() and replies.is_file():
            return
        time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
    raise TimeoutError(f"NeoCSCP did not create mailbox spools within {timeout:g}s; see {log_path}")


def start_session(
    app_binary: Path,
    home_folder: Path,
    sessions_dir: Path = DEFAULT_SESSIONS_DIR,
    app_cwd: Path | None = None,
    startup_timeout: float = 15.0,
    windowed: bool = False,
    headless: bool = False,
) -> tuple[Path, Path, subprocess.Popen[bytes]]:
    app = _absolute(app_binary)
    home = _absolute(home_folder)
    root = _absolute(sessions_dir)
    working_directory = _absolute(app_cwd) if app_cwd is not None else None

    if not app.is_file() or not os.access(app, os.X_OK):
        raise ValueError(f"app binary not found or not executable: {app}")
    if not home.is_dir():
        raise ValueError(f"home folder does not exist: {home}")
    if "\n" in str(home) or "\r" in str(home):
        raise ValueError("home folder path cannot contain a newline")
    if working_directory is not None and not working_directory.is_dir():
        raise ValueError(f"app working directory does not exist: {working_directory}")
    if startup_timeout <= 0:
        raise ValueError("startup timeout must be greater than zero")
    if windowed and headless:
        raise ValueError("--windowed and --headless cannot be used together")

    root.mkdir(parents=True, exist_ok=True)
    session_dir = Path(tempfile.mkdtemp(prefix="session-", dir=root))
    home_ini = session_dir / "home.ini"
    home_ini.write_text(f"[home]\nfolder = {home}\n", encoding="utf-8")
    log_path = session_dir / "app.log"

    command = [
        str(app),
        "--mailbox-dir",
        str(session_dir),
        "--home-ini",
        str(home_ini),
    ]
    if windowed:
        command.append("--windowed")
    elif headless:
        command.append("--headless")
    try:
        with log_path.open("wb") as log_stream:
            process = subprocess.Popen(
                command,
                cwd=str(working_directory) if working_directory is not None else None,
                stdin=subprocess.DEVNULL,
                stdout=log_stream,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        _wait_for_mailbox(process, session_dir, startup_timeout, log_path)
    except Exception:
        if "process" in locals():
            _stop_process(process)
        raise
    return session_dir, home_ini, process


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-binary", type=Path, required=True, help="NeoCSCP machine executable")
    parser.add_argument("--home-folder", type=Path, required=True, help="Existing machine home directory")
    parser.add_argument(
        "--sessions-dir",
        type=Path,
        default=DEFAULT_SESSIONS_DIR,
        help=f"Parent directory for fresh mailbox sessions (default: {DEFAULT_SESSIONS_DIR})",
    )
    parser.add_argument("--app-cwd", type=Path, help="Optional working directory for the application")
    parser.add_argument("--startup-timeout", type=float, default=15.0)
    display_mode = parser.add_mutually_exclusive_group()
    display_mode.add_argument("--windowed", action="store_true", help="Show the application window")
    display_mode.add_argument("--headless", action="store_true", help="Run explicitly without a display")
    args = parser.parse_args(argv)
    try:
        session_dir, home_ini, process = start_session(
            args.app_binary,
            args.home_folder,
            sessions_dir=args.sessions_dir,
            app_cwd=args.app_cwd,
            startup_timeout=args.startup_timeout,
            windowed=args.windowed,
            headless=args.headless,
        )
    except (OSError, RuntimeError, TimeoutError, ValueError) as exc:
        parser.error(str(exc))

    config = build_client_config(sys.executable, session_dir)
    print(json.dumps(config, ensure_ascii=False, indent=2))
    print(
        f"Started NeoCSCP PID {process.pid}; mailbox: {session_dir}; home ini: {home_ini}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
