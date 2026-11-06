"""Enlace seguro entre una orden autorizada y el supervisor externo."""

import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from uuid import uuid4

from .command_journal import CommandJournal
from .config import state_root
from .filesystem import atomic_write_json, durable_unlink, private_directory
from .supervisor_worker import supervisor_guard


class SupervisorSession:
    def __init__(self, config, command, launcher=None):
        self.config = config
        self.command = command
        self.launcher = launcher or subprocess.Popen
        self.root = state_root(config) / config.box_id / "supervisor"
        private_directory(self.root)

        self.session_id = str(command.session_id)
        self.lease_id = str(uuid4())
        self.lease_path = self.root / (self.session_id + ".lease.json")
        self.heartbeat_path = self.root / (self.session_id + ".heartbeat.json")
        self.status_path = self.root / (self.session_id + ".status.json")
        self.active_path = self.root / "active.json"

        self.process = None
        self.sequence = 0
        self._last_pulse = 0.0
        self._stopping = False
        self._lock = threading.RLock()

    def _identity(self):
        return {
            "version": 1,
            "box": self.config.box_id,
            "session_id": self.session_id,
            "lease_id": self.lease_id,
        }

    def _authorized(self):
        now = datetime.now(timezone.utc)
        command = self.command

        if (
            command.kind != "inicio"
            or command.box != self.config.box_id
            or not command.scheduled_start <= now < command.scheduled_end
        ):
            raise RuntimeError("SUPERVISOR_AUTHORIZATION_INVALID")

        saved = CommandJournal(
            state_root(self.config), self.config.box_id
        ).get(command.command_id)

        if (
            saved is None
            or saved["state"] != "prepared"
            or saved["kind"] != "inicio"
            or saved["session_id"] != self.session_id
            or datetime.fromisoformat(saved["scheduled_end"])
            != command.scheduled_end
        ):
            raise RuntimeError("SUPERVISOR_COMMAND_NOT_PREPARED")

    def _current(self):
        try:
            data = json.loads(self.active_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return False
        return isinstance(data, dict) and all(
            data.get(key) == value
            for key, value in self._identity().items()
        )

    def _write_heartbeat(self, *, stop_requested=False, capture_fault=None):
        atomic_write_json(self.heartbeat_path, {
            **self._identity(),
            "sequence": self.sequence,
            "stop_requested": stop_requested,
            "capture_fault": capture_fault,
        })

    def start(self, ready_timeout=3.0):
        self._authorized()
        if self.process is not None:
            raise RuntimeError("SUPERVISOR_ALREADY_STARTED")

        with supervisor_guard(self.root):
            if self.active_path.exists():
                raise RuntimeError("SUPERVISOR_RECOVERY_REQUIRED")

            atomic_write_json(self.lease_path, {
                **self._identity(),
                "authorized_end": self.command.scheduled_end.isoformat(),
                "command_id": str(self.command.command_id),
            })
            self._write_heartbeat()
            atomic_write_json(self.active_path, self._identity())

            flags = 0
            if os.name == "nt":
                flags = (
                    subprocess.CREATE_NEW_PROCESS_GROUP
                    | subprocess.DETACHED_PROCESS
                )

            try:
                self.process = self.launcher(
                    [
                        sys.executable,
                        "-m",
                        "psycode_agent.supervisor_worker",
                        "--lease",
                        str(self.lease_path),
                    ],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                    creationflags=flags,
                )
            except Exception:
                durable_unlink(self.active_path)
                raise

        deadline = time.monotonic() + ready_timeout
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                break
            try:
                status = json.loads(
                    self.status_path.read_text(encoding="utf-8")
                )
                if (
                    status.get("session_id") == self.session_id
                    and status.get("lease_id") == self.lease_id
                    and status.get("stop_state") == "watching"
                ):
                    return
            except (OSError, ValueError, TypeError, AttributeError):
                pass
            time.sleep(0.05)

        self.retire()
        raise RuntimeError("SUPERVISOR_START_FAILED")

    def pulse(self, *, force=False, capture_fault=None):
        with self._lock:
            if self._stopping:
                return
            if (self.process is None
                    or self.process.poll() is not None):
                raise RuntimeError("SUPERVISOR_PROCESS_EXITED")
            if not self._current():
                raise RuntimeError("SUPERVISOR_LEASE_LOST")
            now = time.monotonic()
            if not force and now - self._last_pulse < 1.0:
                return
            self.sequence += 1
            self._write_heartbeat(capture_fault=capture_fault)
            self._last_pulse = now

    def request_stop(self, capture_fault=None):
        with self._lock:
            if self._stopping:
                return
            self._stopping = True
            self.sequence += 1
            self._write_heartbeat(
                stop_requested=True,
                capture_fault=capture_fault,
            )

    def retire(self):
        """Retirar solo después de verificar el cierre físico de OBS."""
        with supervisor_guard(self.root):
            if self._current():
                durable_unlink(self.active_path)
