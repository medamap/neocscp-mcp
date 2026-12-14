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
    python_executable: str | os.PathLike[str], mailbox_dir: str | os.PathLike[str]
) -> dict[str, Any]:
    """Build the stdio client configuration for an installed package and mailbox."""
    return {
        "mcpServers": {
            "neocscp": {
                "command": _absolute_path(python_executable),
                "args": [
                    "-m",
                    "neocscp_mcp",
                    "--mailbox-dir",
                    _absolute_path(mailbox_dir),
                ],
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
        required=True,
        help="Mailbox directory used by the running NeoCSCP application",
    )
    args = parser.parse_args(argv)
    mailbox_dir = Path(_absolute_path(args.mailbox_dir))
    mailbox_dir.mkdir(parents=True, exist_ok=True)
    print(
        json.dumps(
            build_client_config(args.python_executable, mailbox_dir),
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
