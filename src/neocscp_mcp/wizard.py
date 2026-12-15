"""Interactive app discovery, configuration, launch, and mailbox binding."""
from __future__ import annotations

import asyncio
import configparser
import json
import logging
import os
import plistlib
import re
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import Context
from pydantic import BaseModel, Field, create_model

from .mailbox import MailboxClient, MailboxError, MailboxReply
from .sessions import (
    ActiveSession,
    SessionAlreadyBoundError,
    SessionManager,
    stop_process,
)

_LOG = logging.getLogger(__name__)
DEFAULT_SESSIONS_DIR = Path.home() / ".local" / "share" / "neocscp" / "sessions"
SUPPORT_INI_DIR = Path.home() / "Library" / "Application Support" / "NeoCSCP"


@dataclass(frozen=True)
class AppCandidate:
    machine_id: str
    display_name: str
    executable: Path
    bundle: Path | None
    bundle_identifier: str | None = None

    @property
    def choice_value(self) -> str:
        return str(self.bundle if self.bundle is not None else self.executable)

    def as_choice(self) -> dict[str, str]:
        return {
            "value": self.choice_value,
            "machine_id": self.machine_id,
            "name": self.display_name,
            "app": self.choice_value,
        }


@dataclass
class LaunchFlow:
    flow_id: str
    machine_name: str
    requested_app_root: str | None = None
    extra_app_roots: list[str] = field(default_factory=list)
    stage: str = "find_app"
    pending_question: dict[str, Any] | None = None
    candidates: list[AppCandidate] = field(default_factory=list)
    candidate: AppCandidate | None = None
    ini_path: Path | None = None
    ini_content: str = ""
    home_folder: Path | None = None


class LaunchWizard:
    """Keep all launch questions and answers inside a recoverable wizard flow."""

    def __init__(
        self,
        sessions: SessionManager,
        *,
        app_root: str | Path | None = None,
        sessions_dir: str | Path = DEFAULT_SESSIONS_DIR,
        startup_timeout: float = 30.0,
        mailbox_timeout: float = 12.0,
        poll_interval: float = 0.05,
    ) -> None:
        self.sessions = sessions
        self.app_root = Path(app_root).expanduser() if app_root is not None else None
        self.sessions_dir = Path(sessions_dir).expanduser()
        self.startup_timeout = startup_timeout
        self.mailbox_timeout = mailbox_timeout
        self.poll_interval = poll_interval
        self._flows: dict[str, LaunchFlow] = {}
        self._lock = threading.RLock()

    def start(
        self,
        machine_name: str,
        *,
        app_root: str | None = None,
    ) -> dict[str, Any]:
        if self.sessions.current() is not None:
            return {
                "status": "error",
                "error_code": "session_already_bound",
                "message": "A session is already bound. Call close_session before launching another machine.",
            }
        requested_name = machine_name.strip() if isinstance(machine_name, str) else ""
        if not requested_name:
            return {"status": "error", "error_code": "invalid_machine_name", "message": "machine_name is required."}
        flow = LaunchFlow(
            flow_id=uuid.uuid4().hex,
            machine_name=requested_name,
            requested_app_root=app_root,
        )
        with self._lock:
            self._flows[flow.flow_id] = flow
        return self._advance(flow)

    def answer(self, flow_id: str, answer: str | bool) -> dict[str, Any]:
        with self._lock:
            flow = self._flows.get(flow_id)
        if flow is None:
            return {
                "status": "error",
                "error_code": "unknown_flow",
                "message": "No active wizard flow has that flow_id. Start a new launch_machine request.",
            }
        return self._advance(flow, answer)

    def abandon(self, flow_id: str) -> None:
        with self._lock:
            self._flows.pop(flow_id, None)

    def _advance(self, flow: LaunchFlow, answer: str | bool | None = None) -> dict[str, Any]:
        if flow.stage == "await_app_root":
            raw = str(answer or "").strip()
            path = Path(raw).expanduser() if raw else Path()
            if not raw or not path.is_dir():
                return self._needs_input(
                    flow,
                    "await_app_root",
                    "app_root",
                    "No app root containing the requested machine was found. Enter a directory containing the app bundle.",
                    expected="absolute or user-relative directory path",
                )
            flow.extra_app_roots.append(str(path))
            flow.stage = "find_app"
            return self._advance(flow)

        if flow.stage == "await_app_choice":
            selected = self._select_candidate(flow, answer)
            if selected is None:
                return self._needs_input(
                    flow,
                    "await_app_choice",
                    "machine_choice",
                    "Choose one of the discovered app variants; no variant will be guessed.",
                    choices=[candidate.as_choice() for candidate in flow.candidates],
                )
            flow.candidate = selected
            return self._prepare_ini(flow)

        if flow.stage == "await_home_folder":
            raw = str(answer or "").strip()
            if not raw:
                return self._needs_input(
                    flow,
                    "await_home_folder",
                    "home_folder",
                    f"Set a home folder for {flow.candidate.machine_id if flow.candidate else flow.machine_name}.",
                    expected="directory path",
                )
            path = Path(raw).expanduser()
            if not path.is_absolute() and flow.ini_path is not None:
                path = flow.ini_path.parent / path
            path = Path(os.path.abspath(path))
            if path.exists() and not path.is_dir():
                return self._needs_input(
                    flow,
                    "await_home_folder",
                    "home_folder",
                    f"{path} exists but is not a directory. Enter a directory path for the machine home.",
                    expected="directory path",
                )
            flow.home_folder = path
            if not path.is_dir():
                return self._needs_input(
                    flow,
                    "await_home_create",
                    "create_home",
                    f"The selected home folder does not exist: {path}. May I create it?",
                    answer_type="boolean",
                    choices=[{"value": True, "name": "Create the directory"}, {"value": False, "name": "Cancel"}],
                )
            return self._launch(flow)

        if flow.stage == "await_home_create":
            confirmed = _parse_confirmation(answer)
            if confirmed is None:
                return self._needs_input(
                    flow,
                    "await_home_create",
                    "create_home",
                    f"Confirm whether to create {flow.home_folder}.",
                    answer_type="boolean",
                    choices=[{"value": True, "name": "Create the directory"}, {"value": False, "name": "Cancel"}],
                )
            if not confirmed:
                self.abandon(flow.flow_id)
                return {"status": "cancelled", "flow_id": flow.flow_id, "message": "Home-folder creation was declined; no directory was created."}
            try:
                assert flow.home_folder is not None
                flow.home_folder.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                return self._finish_error(flow, "home_folder_create_failed", f"Unable to create {flow.home_folder}: {exc}")
            if not flow.home_folder.is_dir():
                return self._finish_error(flow, "home_folder_create_failed", f"The selected path is not a directory: {flow.home_folder}")
            return self._launch(flow)

        return self._locate_app(flow)

    def _locate_app(self, flow: LaunchFlow) -> dict[str, Any]:
        roots: list[Path] = []
        env_root = os.environ.get("NEOCSCP_APP_ROOT")
        for raw in (env_root, self.app_root, flow.requested_app_root, *flow.extra_app_roots):
            if raw is None or not str(raw).strip():
                continue
            path = Path(raw).expanduser()
            if path not in roots:
                roots.append(path)

        checked: list[str] = []
        for root in roots:
            checked.append(str(root))
            if not root.is_dir() and not (root.name.lower().endswith(".app") and root.is_dir()):
                continue
            found = find_apps(root)
            matches = match_apps(flow.machine_name, found)
            if matches:
                flow.candidates = matches
                if len(matches) == 1:
                    flow.candidate = matches[0]
                    return self._prepare_ini(flow)
                return self._needs_input(
                    flow,
                    "await_app_choice",
                    "machine_choice",
                    f"Several apps match {flow.machine_name}. Choose the exact variant to launch.",
                    choices=[candidate.as_choice() for candidate in matches],
                )

        checked_text = ", ".join(checked) if checked else "no configured roots"
        return self._needs_input(
            flow,
            "await_app_root",
            "app_root",
            f"No matching app was found in {checked_text}. Enter the folder containing the {flow.machine_name} app.",
            expected="directory path",
        )

    def _prepare_ini(self, flow: LaunchFlow) -> dict[str, Any]:
        candidate = flow.candidate
        if candidate is None:
            return self._finish_error(flow, "app_not_selected", "No app variant is selected.")
        try:
            ini_path, ini_content = app_ini_source(candidate)
        except (OSError, UnicodeError, configparser.Error) as exc:
            return self._finish_error(flow, "ini_read_failed", f"Unable to read the app ini: {exc}")
        flow.ini_path = ini_path
        flow.ini_content = ini_content
        try:
            raw_home = parse_home_folder(ini_content)
        except ValueError as exc:
            return self._finish_error(flow, "ini_parse_failed", str(exc))
        if raw_home:
            home = Path(raw_home).expanduser()
            if not home.is_absolute():
                home = ini_path.parent / home
            flow.home_folder = Path(os.path.abspath(home))
            if flow.home_folder.is_dir():
                return self._launch(flow)
            if flow.home_folder.exists():
                return self._needs_input(
                    flow,
                    "await_home_folder",
                    "home_folder",
                    f"The ini points to {flow.home_folder}, which is not a directory. Enter a valid machine home folder.",
                    expected="directory path",
                )
            return self._needs_input(
                flow,
                "await_home_create",
                "create_home",
                f"The ini points to a home folder that does not exist: {flow.home_folder}. May I create it?",
                answer_type="boolean",
                choices=[{"value": True, "name": "Create the directory"}, {"value": False, "name": "Cancel"}],
            )
        return self._needs_input(
            flow,
            "await_home_folder",
            "home_folder",
            f"The ini for {candidate.machine_id} has no non-empty [home] folder entry. Which directory should be used as its home folder?",
            expected="directory path",
        )

    def _select_candidate(self, flow: LaunchFlow, answer: str | bool | None) -> AppCandidate | None:
        value = str(answer or "").strip()
        if not value:
            return None
        exact = [candidate for candidate in flow.candidates if value == candidate.choice_value]
        if len(exact) == 1:
            return exact[0]
        by_id = [candidate for candidate in flow.candidates if value.casefold() == candidate.machine_id.casefold()]
        if len(by_id) == 1:
            return by_id[0]
        by_name = [candidate for candidate in flow.candidates if value.casefold() == candidate.display_name.casefold()]
        if len(by_name) == 1:
            return by_name[0]
        if value.isdigit():
            index = int(value) - 1
            if 0 <= index < len(flow.candidates):
                return flow.candidates[index]
        return None

    def _needs_input(
        self,
        flow: LaunchFlow,
        stage: str,
        field_name: str,
        message: str,
        *,
        expected: str | None = None,
        answer_type: str = "string",
        choices: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        flow.stage = stage
        question: dict[str, Any] = {
            "kind": field_name,
            "message": message,
            "field": "answer",
            "answer_type": answer_type,
        }
        if expected:
            question["expected"] = expected
        if choices is not None:
            question["choices"] = choices
        flow.pending_question = question
        result: dict[str, Any] = {
            "status": "needs_input",
            "flow_id": flow.flow_id,
            "question": message,
            "input": question,
            "reply_with": "Call wizard_answer with this flow_id and the user's answer.",
        }
        return result

    def _launch(self, flow: LaunchFlow) -> dict[str, Any]:
        candidate = flow.candidate
        ini_path = flow.ini_path
        home_folder = flow.home_folder
        if candidate is None or ini_path is None or home_folder is None:
            return self._finish_error(flow, "wizard_state_incomplete", "The selected app or home-folder setup is incomplete.")
        if not home_folder.is_dir():
            return self._finish_error(flow, "home_folder_missing", f"Home folder is not available: {home_folder}")

        process: subprocess.Popen[bytes] | None = None
        log_path: Path | None = None
        session_dir: Path | None = None
        try:
            updated_ini = set_home_folder(flow.ini_content, str(home_folder))
            write_ini_atomically(ini_path, updated_ini)
            self.sessions_dir.mkdir(parents=True, exist_ok=True)
            session_dir = Path(tempfile.mkdtemp(prefix=f"{candidate.machine_id}-", dir=self.sessions_dir))
            log_path = session_dir / "app.log"
            command = [
                str(candidate.executable),
                "--machine",
                candidate.machine_id,
                "--mailbox-dir",
                str(session_dir),
                "--home-ini",
                str(ini_path),
                "--config",
                str(ini_path),
            ]
            app_cwd = candidate.bundle.parent if candidate.bundle is not None else candidate.executable.parent
            with log_path.open("wb") as log_stream:
                process = subprocess.Popen(
                    command,
                    cwd=str(app_cwd),
                    stdin=subprocess.DEVNULL,
                    stdout=log_stream,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            self._wait_for_spools(process, session_dir, log_path)
            mailbox = MailboxClient(
                session_dir,
                timeout=self.mailbox_timeout,
                poll_interval=self.poll_interval,
            )
            reply = mailbox.request("device.catalog", {})
            _verify_catalog_reply(reply)
            active = ActiveSession(
                mailbox=mailbox,
                mailbox_dir=str(session_dir),
                machine_name=candidate.display_name,
                machine_id=candidate.machine_id,
                app_path=str(candidate.executable),
                process=process,
                started_by="wizard",
            )
            self.sessions.bind(active)
        except (OSError, RuntimeError, TimeoutError, MailboxError, ValueError, SessionAlreadyBoundError) as exc:
            if process is not None:
                stop_process(process)
            log_tail = _read_log_tail(log_path) if log_path is not None else ""
            detail = str(exc)
            if log_tail:
                detail += "\nApplication log tail:\n" + log_tail
            return self._finish_error(flow, "launch_failed", detail)

        self.abandon(flow.flow_id)
        return {
            "status": "ready",
            "machine": {"name": candidate.display_name, "id": candidate.machine_id},
            "app_path": str(candidate.executable),
            "app_pid": process.pid if process is not None else None,
            "mailbox_dir": str(session_dir),
            "config_ini": str(ini_path),
            "catalog_ready": True,
        }

    def _wait_for_spools(
        self,
        process: subprocess.Popen[bytes],
        session_dir: Path,
        log_path: Path,
    ) -> None:
        inbox = session_dir / "inbox" / "commands.jsonl"
        replies = session_dir / "outbox" / "replies.jsonl"
        deadline = time.monotonic() + self.startup_timeout
        while time.monotonic() < deadline:
            code = process.poll()
            if code is not None:
                raise RuntimeError(f"App exited with status {code} before mailbox startup. {log_path}")
            if inbox.is_file() and replies.is_file():
                return
            time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
        raise TimeoutError(f"App did not create mailbox spools within {self.startup_timeout:g}s. {log_path}")

    def _finish_error(self, flow: LaunchFlow, code: str, message: str) -> dict[str, Any]:
        self.abandon(flow.flow_id)
        return {"status": "error", "error_code": code, "flow_id": flow.flow_id, "message": message}


def find_apps(root: str | Path) -> list[AppCandidate]:
    """Find app bundles below a root; a bundle root itself is accepted too."""
    base = Path(root).expanduser()
    if not base.is_dir():
        return []
    candidates: list[AppCandidate] = []
    if base.name.lower().endswith(".app"):
        candidate = _candidate_from_bundle(base)
        return [candidate] if candidate is not None else []

    ignored = {".git", ".venv", "__pycache__", "node_modules", ".pytest_cache"}
    for current, dirs, _files in os.walk(base, followlinks=False):
        dirs[:] = [name for name in dirs if name not in ignored and not name.startswith(".")]
        current_path = Path(current)
        app_dirs = [current_path / name for name in dirs if name.lower().endswith(".app")]
        for app_dir in app_dirs:
            candidate = _candidate_from_bundle(app_dir)
            if candidate is not None:
                candidates.append(candidate)
        dirs[:] = [name for name in dirs if not name.lower().endswith(".app")]

    if candidates:
        return _unique_candidates(candidates)

    # Support a root containing a plain executable for non-bundle installations.
    try:
        children = sorted(base.iterdir(), key=lambda path: path.name.casefold())
    except OSError:
        return []
    for path in children:
        if not path.is_file() or path.name.startswith(".") or not os.access(path, os.X_OK):
            continue
        stem = path.name[:-5] if path.name.endswith("-real") else path.stem
        machine_id = stem.casefold()
        if not machine_id or not machine_id.isalnum():
            continue
        candidates.append(AppCandidate(machine_id, stem, path, None))
    return _unique_candidates(candidates)


def _candidate_from_bundle(bundle: Path) -> AppCandidate | None:
    macos = bundle / "Contents" / "MacOS"
    if not macos.is_dir():
        return None
    info_path = bundle / "Contents" / "Info.plist"
    info: dict[str, Any] = {}
    try:
        with info_path.open("rb") as stream:
            parsed = plistlib.load(stream)
        if isinstance(parsed, dict):
            info = parsed
    except (OSError, plistlib.InvalidFileException, ValueError):
        pass

    bundle_id = info.get("CFBundleIdentifier")
    bundle_id = bundle_id if isinstance(bundle_id, str) else None
    id_from_plist = bundle_id.rsplit(".", 1)[-1] if bundle_id else ""
    machine_id = id_from_plist or bundle.stem
    if machine_id.endswith("-real"):
        machine_id = machine_id[:-5]
    machine_id = machine_id.strip().casefold()
    if not machine_id:
        return None

    real = macos / f"{machine_id}-real"
    executable: Path | None = real if real.is_file() and os.access(real, os.X_OK) else None
    if executable is None:
        executable_name = info.get("CFBundleExecutable")
        if isinstance(executable_name, str):
            proposed = macos / executable_name
            if proposed.is_file() and os.access(proposed, os.X_OK):
                executable = proposed
    if executable is None:
        try:
            alternatives = sorted(
                path for path in macos.iterdir()
                if path.is_file() and os.access(path, os.X_OK) and path.name.endswith("-real")
            )
        except OSError:
            alternatives = []
        if len(alternatives) == 1:
            executable = alternatives[0]
            machine_id = executable.name[:-5].casefold()
    if executable is None:
        try:
            alternatives = sorted(
                path for path in macos.iterdir()
                if path.is_file() and os.access(path, os.X_OK)
            )
        except OSError:
            alternatives = []
        if len(alternatives) == 1:
            executable = alternatives[0]
    if executable is None:
        return None

    display_name = info.get("CFBundleDisplayName") or info.get("CFBundleName") or bundle.stem
    if not isinstance(display_name, str):
        display_name = bundle.stem
    return AppCandidate(machine_id, display_name, executable, bundle, bundle_id)


def match_apps(machine_name: str, candidates: list[AppCandidate]) -> list[AppCandidate]:
    query = _normalize(machine_name)
    if not query:
        return []
    matches: list[AppCandidate] = []
    for candidate in candidates:
        fields = {
            _normalize(candidate.machine_id),
            _normalize(candidate.display_name),
            _normalize(candidate.bundle.stem if candidate.bundle else candidate.executable.name),
        }
        if any(value == query or value.startswith(query) for value in fields if value):
            matches.append(candidate)
    return _unique_candidates(matches)


def _normalize(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())


def _unique_candidates(candidates: list[AppCandidate]) -> list[AppCandidate]:
    by_path: dict[str, AppCandidate] = {}
    for candidate in candidates:
        by_path.setdefault(candidate.choice_value, candidate)
    return sorted(by_path.values(), key=lambda candidate: (candidate.machine_id, candidate.choice_value))


def app_ini_source(candidate: AppCandidate) -> tuple[Path, str]:
    """Use the same adjacent/resource/Application Support precedence as the macOS launcher."""
    if candidate.bundle is None:
        target = SUPPORT_INI_DIR / f"{candidate.machine_id}.ini"
        if target.is_file():
            return target, target.read_text(encoding="utf-8")
        return target, "[home]\nfolder = \n"

    adjacent = candidate.bundle.parent / f"{candidate.machine_id}.ini"
    embedded = candidate.bundle / "Contents" / "Resources" / f"{candidate.machine_id}.ini"
    support = SUPPORT_INI_DIR / f"{candidate.machine_id}.ini"
    if adjacent.is_file() and os.access(adjacent, os.R_OK):
        target = adjacent if os.access(adjacent, os.W_OK) else support
        return target, adjacent.read_text(encoding="utf-8")
    if embedded.is_file() and os.access(embedded, os.R_OK):
        target = adjacent if os.access(adjacent.parent, os.W_OK) else support
        return target, embedded.read_text(encoding="utf-8")
    if support.is_file() and os.access(support, os.R_OK):
        return support, support.read_text(encoding="utf-8")
    target = adjacent if os.access(adjacent.parent, os.W_OK) else support
    return target, "[home]\nfolder = \n"


def parse_home_folder(ini_content: str) -> str | None:
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(ini_content)
    except configparser.Error as exc:
        raise ValueError(f"invalid app ini: {exc}") from exc
    if not parser.has_section("home"):
        return None
    value = parser.get("home", "folder", fallback="").strip()
    return value or None


def set_home_folder(ini_content: str, home_folder: str) -> str:
    """Update only [home] folder, retaining other lines and settings verbatim."""
    newline = "\r\n" if "\r\n" in ini_content else "\n"
    lines = ini_content.splitlines(keepends=True)
    home_header: int | None = None
    home_end = len(lines)
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1].strip().casefold()
            if section == "home" and home_header is None:
                home_header = index
            elif home_header is not None:
                home_end = index
                break
    replacement = f"folder = {home_folder}{newline}"
    if home_header is None:
        prefix = ini_content
        if prefix and not prefix.endswith(("\n", "\r")):
            prefix += newline
        if prefix and not prefix.endswith(newline + newline):
            prefix += newline
        return prefix + f"[home]{newline}" + replacement

    for index in range(home_header + 1, home_end):
        line = lines[index]
        match = re.match(r"^([ \t]*)folder([ \t]*=[ \t]*)(.*?)(\r?\n)?$", line, flags=re.IGNORECASE)
        if match:
            line_ending = match.group(4) or newline
            lines[index] = f"{match.group(1)}folder{match.group(2)}{home_folder}{line_ending}"
            return "".join(lines)
    lines.insert(home_header + 1, replacement)
    return "".join(lines)


def write_ini_atomically(path: Path, contents: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    existing_mode: int | None = None
    try:
        existing_mode = path.stat().st_mode & 0o777
    except FileNotFoundError:
        pass
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as stream:
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        if existing_mode is not None:
            os.chmod(temporary, existing_mode)
        os.replace(temporary, path)
    except Exception:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise


def _verify_catalog_reply(reply: MailboxReply) -> None:
    status = reply.envelope.get("status")
    if status != "ok":
        raise RuntimeError(f"device.catalog returned status {status!r}: {json.dumps(reply.as_dict(), ensure_ascii=False)}")
    if isinstance(reply.payload, dict) and reply.payload.get("error"):
        raise RuntimeError(f"device.catalog returned an error: {reply.payload['error']}")


def _read_log_tail(path: Path | None) -> str:
    if path is None:
        return ""
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-3000:].strip()
    except OSError:
        return ""


def _parse_confirmation(answer: str | bool | None) -> bool | None:
    if isinstance(answer, bool):
        return answer
    if not isinstance(answer, str):
        return None
    value = answer.strip().casefold()
    if value in {"yes", "y", "true", "1", "create", "作成", "作成する", "はい", "する"}:
        return True
    if value in {"no", "n", "false", "0", "cancel", "取消", "キャンセル", "いいえ", "しない"}:
        return False
    return None


def _elicitation_model(question: dict[str, Any]) -> type[BaseModel]:
    description = question.get("message") or "Provide the requested wizard input."
    choices = question.get("choices") or []
    if choices:
        rendered_choices = [
            f"- {choice.get('name') or choice.get('value')}: {choice.get('value')}"
            for choice in choices
            if isinstance(choice, dict) and choice.get("value") is not None
        ]
        if rendered_choices:
            description = f"{description}\nAvailable choices:\n" + "\n".join(rendered_choices)
    if question.get("answer_type") == "boolean":
        answer_type: Any = bool
    else:
        answer_type = str
    return create_model(
        "WizardElicitationAnswer",
        answer=(answer_type, Field(description=description)),
    )


async def elicit_or_return(
    result: dict[str, Any],
    ctx: Context | None,
    wizard: LaunchWizard,
) -> dict[str, Any]:
    """Ask in-band when supported; otherwise return the structured wizard question."""
    while result.get("status") == "needs_input":
        question = result.get("input")
        if not isinstance(question, dict) or ctx is None:
            return result
        try:
            elicited = await ctx.elicit(
                str(question.get("message", "")),
                _elicitation_model(question),
            )
        except Exception as exc:
            _LOG.debug("Client elicitation unavailable; returning wizard input: %s", exc)
            return result
        action = getattr(elicited, "action", None)
        if action == "accept":
            data = getattr(elicited, "data", None)
            answer = getattr(data, "answer", None) if data is not None else None
            if answer is None and isinstance(data, dict):
                answer = data.get("answer")
            if answer is None:
                return result
            result = await asyncio.to_thread(wizard.answer, str(result["flow_id"]), answer)
            continue
        wizard.abandon(str(result.get("flow_id", "")))
        return {
            "status": "cancelled",
            "flow_id": result.get("flow_id"),
            "message": "The wizard was cancelled before changing the ini or launching an app.",
            "elicitation_action": action,
        }
    return result


def attach_session(
    sessions: SessionManager,
    mailbox_dir: str | Path,
    *,
    timeout: float = 12.0,
    poll_interval: float = 0.05,
    machine_name: str | None = None,
    machine_id: str | None = None,
) -> dict[str, Any]:
    """Bind an already-running app after confirming that its live catalog answers."""
    if sessions.current() is not None:
        return {
            "status": "error",
            "error_code": "session_already_bound",
            "message": "A session is already bound. Call close_session before attaching another.",
        }
    mailbox = MailboxClient(mailbox_dir, timeout=timeout, poll_interval=poll_interval)
    problem = mailbox.readiness_error()
    if problem:
        return {"status": "error", "error_code": "mailbox_not_ready", "message": problem}
    try:
        reply = mailbox.request("device.catalog", {})
        _verify_catalog_reply(reply)
        sessions.bind(
            ActiveSession(
                mailbox=mailbox,
                mailbox_dir=str(mailbox.root),
                machine_name=machine_name,
                machine_id=machine_id,
                app_path=None,
                process=None,
                started_by="attached",
            )
        )
    except (MailboxError, RuntimeError, SessionAlreadyBoundError, ValueError) as exc:
        return {"status": "error", "error_code": "attach_failed", "message": str(exc)}
    return {
        "status": "ready",
        "machine": {"name": machine_name, "id": machine_id},
        "app_path": None,
        "app_pid": None,
        "mailbox_dir": str(mailbox.root),
        "started_by": "attached",
        "catalog_ready": True,
    }
