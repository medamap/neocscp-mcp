import json
import os
import sys
from pathlib import Path

import pytest

from neocscp_mcp.client_config import build_client_config
from scripts import start_session


def test_client_config_uses_absolute_paths_without_resolving_interpreter_symlink(tmp_path: Path) -> None:
    python = tmp_path / "venv with spaces" / "bin" / "python"
    mailbox = tmp_path / "mailbox session"
    config = build_client_config(python, mailbox)
    server = config["mcpServers"]["neocscp"]

    assert server["command"] == os.path.abspath(python)
    assert server["args"] == [
        "-m",
        "neocscp_mcp",
        "--mailbox-dir",
        os.path.abspath(mailbox),
    ]
    assert Path(server["command"]).is_absolute()
    assert Path(server["args"][-1]).is_absolute()
    assert json.loads(json.dumps(config)) == config


@pytest.mark.parametrize("display_flag", ["--windowed", "--headless"])
def test_session_helper_creates_session_and_prints_matching_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], display_flag: str
) -> None:
    app = tmp_path / "machine executable"
    app.write_text("fixture", encoding="utf-8")
    app.chmod(0o755)
    home = tmp_path / "machine home"
    home.mkdir()
    sessions = tmp_path / "sessions"
    observed: dict[str, object] = {}

    class RunningProcess:
        pid = 4242

        def poll(self) -> None:
            return None

    def fake_popen(command: list[str], **kwargs: object) -> RunningProcess:
        observed["command"] = command
        observed["kwargs"] = kwargs
        mailbox_dir = Path(command[command.index("--mailbox-dir") + 1])
        (mailbox_dir / "inbox").mkdir(parents=True)
        (mailbox_dir / "outbox").mkdir()
        (mailbox_dir / "inbox" / "commands.jsonl").touch()
        (mailbox_dir / "outbox" / "replies.jsonl").touch()
        return RunningProcess()

    monkeypatch.setattr(start_session.subprocess, "Popen", fake_popen)
    result = start_session.main(
        [
            "--app-binary",
            str(app),
            "--home-folder",
            str(home),
            "--sessions-dir",
            str(sessions),
            "--startup-timeout",
            "1",
            display_flag,
        ]
    )
    captured = capsys.readouterr()
    config = json.loads(captured.out)
    server = config["mcpServers"]["neocscp"]
    command = observed["command"]
    assert isinstance(command, list)

    mailbox_dir = Path(command[command.index("--mailbox-dir") + 1])
    home_ini = Path(command[command.index("--home-ini") + 1])
    assert result == 0
    assert mailbox_dir.parent == sessions
    assert mailbox_dir.is_dir()
    assert home_ini.read_text(encoding="utf-8") == f"[home]\nfolder = {home}\n"
    assert command[-1] == display_flag
    assert server["command"] == os.path.abspath(sys.executable)
    assert server["args"][-1] == os.path.abspath(mailbox_dir)
    assert Path(server["command"]).is_file()
    assert Path(server["args"][-1]).is_dir()
    assert "Started NeoCSCP PID 4242" in captured.err
    assert observed["kwargs"]["start_new_session"] is True


def test_client_config_defaults_to_unbound_and_can_include_app_root(tmp_path: Path) -> None:
    python = tmp_path / "venv" / "bin" / "python"
    app_root = tmp_path / "Apps"

    config = build_client_config(python, app_root=app_root)
    server = config["mcpServers"]["neocscp"]

    assert server["command"] == os.path.abspath(python)
    assert server["args"] == ["-m", "neocscp_mcp", "--app-root", os.path.abspath(app_root)]


def test_client_config_cli_omits_mailbox_dir_by_default(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from neocscp_mcp.client_config import main as client_config_main

    python = tmp_path / "venv" / "bin" / "python"
    assert client_config_main(["--python-executable", str(python)]) == 0
    config = json.loads(capsys.readouterr().out)

    assert config["mcpServers"]["neocscp"]["args"] == ["-m", "neocscp_mcp"]
