"""Generate a ready-to-copy MCP client configuration for this checkout."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any


def _absolute_path(path: str | os.PathLike[str]) -> str:
    """Return an absolute path without resolving symlinks such as venv Python."""
    return os.path.abspath(os.path.expanduser(os.fspath(path)))


def build_client_config(
    python_executable: str | os.PathLike[str],
    mailbox_dir: str | os.PathLike[str] | None = None,
    *,
    app_root: str | os.PathLike[str] | None = None,
) -> dict[str, Any]:
    """Build an unbound config by default, or a startup-bound config when given a mailbox."""
    args = ["-m", "neocscp_mcp"]
    if mailbox_dir is not None:
        args.extend(["--mailbox-dir", _absolute_path(mailbox_dir)])
    if app_root is not None:
        args.extend(["--app-root", _absolute_path(app_root)])
    return {
        "mcpServers": {
            "neocscp": {
                "command": _absolute_path(python_executable),
                "args": args,
            }
        }
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--python-executable",
        type=Path,
        default=Path(sys.executable),
        help="Python interpreter containing neocscp-mcp (defaults to this interpreter)",
    )
    parser.add_argument(
        "--mailbox-dir",
        type=Path,
        help="Optional mailbox directory for startup-bound mode; omit for the launch wizard",
    )
    parser.add_argument("--app-root", type=Path, help="Optional app-bundle search root for launch_machine")
    args = parser.parse_args(argv)
    mailbox_dir = Path(_absolute_path(args.mailbox_dir)) if args.mailbox_dir is not None else None
    if mailbox_dir is not None:
        mailbox_dir.mkdir(parents=True, exist_ok=True)
    print(
        json.dumps(
            build_client_config(args.python_executable, mailbox_dir, app_root=args.app_root),
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
