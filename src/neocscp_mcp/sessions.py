"""Runtime binding and lifecycle for NeoCSCP mailbox sessions."""
from __future__ import annotations

import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .mailbox import MailboxClient, MailboxError, MailboxReply


NO_SESSION_MESSAGE = (
    "No NeoCSCP session is bound. Use launch_machine to start an app or "
    "attach_session to bind an already-running app."
)


class NoSessionError(MailboxError):
    """Raised when an operation requires a session but none is bound."""


class SessionAlreadyBoundError(RuntimeError):
    """Raised rather than silently replacing a live session."""


@dataclass
class ActiveSession:
    mailbox: MailboxClient
    mailbox_dir: str
    machine_name: str | None = None
    machine_id: str | None = None
    app_path: str | None = None
    process: subprocess.Popen[bytes] | None = None
    started_by: str = "startup_bound"

    @property
    def pid(self) -> int | None:
        if self.process is not None:
            return self.process.pid
        return None


class SessionManager:
    """Own at most one binding and terminate only processes launched by this server."""

    def __init__(self, initial_mailbox: MailboxClient | None = None) -> None:
        self._lock = threading.RLock()
        self._session: ActiveSession | None = None
        if initial_mailbox is not None:
            self._session = ActiveSession(
                mailbox=initial_mailbox,
                mailbox_dir=str(getattr(initial_mailbox, "root", "")),
                started_by="startup_bound",
            )

    def require_mailbox(self) -> MailboxClient:
        with self._lock:
            if self._session is None:
                raise NoSessionError(NO_SESSION_MESSAGE)
            return self._session.mailbox

    def current(self) -> ActiveSession | None:
        with self._lock:
            return self._session

    def bind(self, session: ActiveSession) -> None:
        with self._lock:
            if self._session is not None:
                raise SessionAlreadyBoundError(
                    "A NeoCSCP session is already bound; call close_session before binding another."
                )
            self._session = session

    def status(self) -> dict[str, Any]:
        session = self.current()
        if session is None:
            return {"status": "no_session", "bound": False, "message": NO_SESSION_MESSAGE}
        return {
            "status": "bound",
            "bound": True,
            "machine": {
                "name": session.machine_name,
                "id": session.machine_id,
            },
            "mailbox_dir": session.mailbox_dir,
            "app_path": session.app_path,
            "app_pid": session.pid,
            "started_by": session.started_by,
        }

    def close_current(self) -> dict[str, Any]:
        with self._lock:
            session = self._session
            self._session = None
        if session is None:
            return {"status": "no_session", "bound": False, "message": NO_SESSION_MESSAGE}

        process_closed = False
        if session.started_by == "wizard" and session.process is not None:
            stop_process(session.process)
            process_closed = True
        return {
            "status": "closed" if process_closed else "detached",
            "bound": False,
            "machine": {"name": session.machine_name, "id": session.machine_id},
            "mailbox_dir": session.mailbox_dir,
            "app_pid": session.pid,
            "process_terminated": process_closed,
            "started_by": session.started_by,
        }

    def shutdown(self) -> None:
        """Stop a wizard-launched process on server exit; never terminate attached apps."""
        with self._lock:
            session = self._session
            self._session = None
        if session is not None and session.started_by == "wizard" and session.process is not None:
            stop_process(session.process)


class SessionMailbox:
    """Mailbox facade whose target can change when the wizard binds a session."""

    def __init__(self, sessions: SessionManager) -> None:
        self._sessions = sessions

    def request(self, command: str, payload: dict[str, Any] | None = None) -> MailboxReply:
        return self._sessions.require_mailbox().request(command, payload)

    def image_for_reply(self, reply: MailboxReply) -> Path | None:
        return self._sessions.require_mailbox().image_for_reply(reply)


def stop_process(process: subprocess.Popen[bytes], *, grace_seconds: float = 3.0) -> None:
    """Terminate a child app, escalating only if it does not exit promptly."""
    if process.poll() is not None:
        return
    try:
        process.terminate()
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=grace_seconds)
    except subprocess.TimeoutExpired:
        try:
            process.kill()
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=grace_seconds)
        except subprocess.TimeoutExpired:
            # Keep shutdown bounded; the caller reports the remaining process state.
            return
