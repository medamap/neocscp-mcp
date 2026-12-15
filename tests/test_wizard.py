import asyncio
import os
import plistlib
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from neocscp_mcp import wizard as wizard_module
from neocscp_mcp.mailbox import MailboxReply
from neocscp_mcp.sessions import SessionManager
from neocscp_mcp.wizard import (
    LaunchWizard,
    attach_session,
    find_apps,
    match_apps,
    parse_home_folder,
    set_home_folder,
)


def make_app(root: Path, machine_id: str, display_name: str | None = None) -> Path:
    bundle = root / f"{machine_id}.app"
    macos = bundle / "Contents" / "MacOS"
    macos.mkdir(parents=True)
    executable = macos / f"{machine_id}-real"
    executable.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    executable.chmod(0o755)
    info = {
        "CFBundleIdentifier": f"org.neocscp.{machine_id}",
        "CFBundleExecutable": executable.name,
        "CFBundleDisplayName": display_name or machine_id,
    }
    with (bundle / "Contents" / "Info.plist").open("wb") as stream:
        plistlib.dump(info, stream)
    return bundle


def test_name_resolution_returns_actual_variants_without_guessing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NEOCSCP_APP_ROOT", raising=False)
    app_root = tmp_path / "apps"
    app_root.mkdir()
    make_app(app_root, "pc8001", "PC-8001")
    make_app(app_root, "pc8001mk2", "PC-8001mkII")

    candidates = find_apps(app_root)
    matches = match_apps("PC-8001", candidates)
    wizard = LaunchWizard(SessionManager(), app_root=app_root, sessions_dir=tmp_path / "sessions")
    result = wizard.start("PC-8001")

    assert {candidate.machine_id for candidate in matches} == {"pc8001", "pc8001mk2"}
    assert result["status"] == "needs_input"
    assert result["input"]["kind"] == "machine_choice"
    assert {choice["machine_id"] for choice in result["input"]["choices"]} == {"pc8001", "pc8001mk2"}
    assert not (tmp_path / "sessions").exists()


def test_name_resolution_requests_app_root_when_none_is_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NEOCSCP_APP_ROOT", raising=False)
    wizard = LaunchWizard(SessionManager(), sessions_dir=tmp_path / "sessions")

    result = wizard.start("X1turbo")

    assert result["status"] == "needs_input"
    assert result["input"]["kind"] == "app_root"
    assert "Enter the folder" in result["question"]


def test_ini_parse_and_update_preserve_other_settings() -> None:
    contents = "[video]\nscale = 2\n\n[home]\nfolder = old\n"

    assert parse_home_folder(contents) == "old"
    assert parse_home_folder("[home]\nfolder = \n") is None
    updated_empty = set_home_folder("[home]\nfolder = \n", "/new/home")
    assert updated_empty == "[home]\nfolder = /new/home\n"
    updated_empty_crlf = set_home_folder("[home]\r\nfolder = \r\n", "/new/home")
    assert updated_empty_crlf == "[home]\r\nfolder = /new/home\r\n"
    updated = set_home_folder(contents, "/new/home")
    assert "scale = 2" in updated
    assert "folder = /new/home" in updated
    with pytest.raises(ValueError, match="invalid app ini"):
        parse_home_folder("[home\nfolder = value\n")


def test_missing_ini_home_returns_question_without_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NEOCSCP_APP_ROOT", raising=False)
    monkeypatch.setattr(wizard_module, "SUPPORT_INI_DIR", tmp_path / "support")
    app_root = tmp_path / "apps"
    app_root.mkdir()
    make_app(app_root, "pc8001", "PC-8001")
    wizard = LaunchWizard(SessionManager(), app_root=app_root, sessions_dir=tmp_path / "sessions")

    result = wizard.start("PC-8001")

    assert result["status"] == "needs_input"
    assert result["input"]["kind"] == "home_folder"
    assert not (tmp_path / "sessions").exists()


def test_missing_home_directory_is_created_only_after_confirmation_and_then_catalog_is_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NEOCSCP_APP_ROOT", raising=False)
    app_root = tmp_path / "apps"
    app_root.mkdir()
    make_app(app_root, "pc8001", "PC-8001")
    home = tmp_path / "machine-home"
    ini_path = app_root / "pc8001.ini"
    ini_path.write_text(f"[home]\nfolder = {home}\n[video]\nscale = 2\n", encoding="utf-8")
    process = SimpleNamespace(pid=404, returncode=None, terminated=False)

    def poll() -> int | None:
        return process.returncode

    def terminate() -> None:
        process.terminated = True
        process.returncode = 0

    def wait(timeout: float | None = None) -> int:
        return int(process.returncode or 0)

    process.poll = poll
    process.terminate = terminate
    process.wait = wait
    process.kill = terminate

    class FakeMailbox:
        def __init__(self, root: str | Path, **_kwargs: object) -> None:
            self.root = Path(root)

        def request(self, command: str, payload: dict | None = None) -> MailboxReply:
            assert command == "device.catalog"
            assert payload == {}
            return MailboxReply("catalog-1", command, {"status": "ok"}, {"machine": {"id": "pc8001"}})

    sessions = SessionManager()
    wizard = LaunchWizard(
        sessions,
        app_root=app_root,
        sessions_dir=tmp_path / "sessions",
        startup_timeout=0.1,
    )
    monkeypatch.setattr(wizard, "_wait_for_spools", lambda *_args: None)
    monkeypatch.setattr(wizard_module.subprocess, "Popen", lambda *_args, **_kwargs: process)
    monkeypatch.setattr(wizard_module, "MailboxClient", FakeMailbox)

    pending = wizard.start("PC-8001")
    assert pending["status"] == "needs_input"
    assert pending["input"]["kind"] == "create_home"
    assert pending["input"]["answer_type"] == "boolean"
    assert not home.exists()

    ready = wizard.answer(pending["flow_id"], True)

    assert ready["status"] == "ready"
    assert home.is_dir()
    assert f"folder = {home}" in ini_path.read_text(encoding="utf-8")
    assert "scale = 2" in ini_path.read_text(encoding="utf-8")
    assert ready["catalog_ready"] is True
    assert sessions.status()["app_pid"] == 404

    closed = sessions.close_current()
    assert closed["status"] == "closed"
    assert closed["process_terminated"] is True
    assert process.terminated is True


def test_attach_session_verifies_catalog_and_close_detaches_without_terminating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FakeMailbox:
        def __init__(self, root: str | Path, **_kwargs: object) -> None:
            self.root = Path(root)

        def readiness_error(self) -> None:
            return None

        def request(self, command: str, payload: dict | None = None) -> MailboxReply:
            assert command == "device.catalog"
            assert payload == {}
            return MailboxReply("catalog-1", command, {"status": "ok"}, {"machine": {"id": "x1turbo"}})

    monkeypatch.setattr(wizard_module, "MailboxClient", FakeMailbox)
    sessions = SessionManager()

    result = attach_session(sessions, tmp_path / "already-running", machine_name="X1turbo", machine_id="x1turbo")

    assert result["status"] == "ready"
    assert result["started_by"] == "attached"
    assert sessions.status()["bound"] is True
    detached = sessions.close_current()
    assert detached["status"] == "detached"
    assert detached["process_terminated"] is False


def test_choice_elicitation_uses_supported_string_field_with_visible_choices() -> None:
    from neocscp_mcp.wizard import _elicitation_model

    model = _elicitation_model(
        {
            "message": "Several apps match.",
            "choices": [
                {"value": "/apps/pc8001.app", "name": "PC-8001"},
                {"value": "/apps/pc8001mk2.app", "name": "PC-8001mkII"},
            ],
        }
    )
    answer_field = model.model_fields["answer"]

    assert answer_field.annotation is str
    assert "PC-8001" in (answer_field.description or "")
    assert "/apps/pc8001mk2.app" in (answer_field.description or "")


def test_elicitation_schema_failure_returns_structured_question() -> None:
    from neocscp_mcp.wizard import elicit_or_return

    question = {
        "status": "needs_input",
        "flow_id": "flow-unsupported",
        "input": {"message": "Choose a variant.", "answer_type": "string"},
    }

    class UnsupportedContext:
        async def elicit(self, _message: str, _model: object) -> object:
            raise RuntimeError("client does not support this elicitation")

    result = asyncio.run(
        elicit_or_return(question, UnsupportedContext(), LaunchWizard(SessionManager()))  # type: ignore[arg-type]
    )

    assert result == question


def test_elicitation_answer_runs_outside_the_event_loop_thread() -> None:
    from neocscp_mcp.wizard import elicit_or_return

    wizard = LaunchWizard(SessionManager())
    answer_threads: list[int] = []
    wizard.answer = lambda flow_id, answer: (  # type: ignore[method-assign]
        answer_threads.append(threading.get_ident()) or {"status": "ready", "flow_id": flow_id, "answer": answer}
    )

    class FakeContext:
        async def elicit(self, _message: str, _model: object) -> object:
            return SimpleNamespace(action="accept", data=SimpleNamespace(answer="/tmp/home"))

    main_thread = threading.get_ident()
    result = asyncio.run(
        elicit_or_return(
            {
                "status": "needs_input",
                "flow_id": "flow-1",
                "input": {"message": "Home folder?", "answer_type": "string"},
            },
            FakeContext(),  # type: ignore[arg-type]
            wizard,
        )
    )

    assert result["status"] == "ready"
    assert answer_threads and answer_threads[0] != main_thread
