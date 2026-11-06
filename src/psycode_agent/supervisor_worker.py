"""Supervisor de seguridad ejecutable fuera del proceso principal."""

import argparse
import json
import os
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from .config import AgentConfig, state_root
from .filesystem import atomic_write_json, lock_file, open_private, private_directory
from .obs_controller import OBSController
from .supervisor_policy import SupervisorPolicy


@contextmanager
def supervisor_guard(root):
    """Bloqueo compartido entre el supervisor y el futuro inicio de OBS."""
    private_directory(root)
    fd = open_private(Path(root) / "guard.lock", os.O_CREAT | os.O_RDWR)
    with os.fdopen(fd, "r+b") as stream:
        lock_file(stream)
        yield


class IndependentSupervisor:
    def __init__(
        self,
        config,
        lease_path,
        *,
        controller_factory=OBSController,
        clock=None,
        utc_clock=None,
        heartbeat_timeout=15.0,
    ):
        self.config = config
        self.root = state_root(config) / config.box_id / "supervisor"
        private_directory(self.root)

        path = Path(lease_path).resolve()
        if path.parent != self.root.resolve():
            raise ValueError("SUPERVISOR_LEASE_PATH_INVALID")

        lease = json.loads(path.read_text(encoding="utf-8-sig"))
        self.session_id = str(UUID(lease["session_id"]))
        self.lease_id = str(UUID(lease["lease_id"]))

        if (
            lease.get("version") != 1
            or lease.get("box") != config.box_id
            or path.name != self.session_id + ".lease.json"
        ):
            raise ValueError("SUPERVISOR_LEASE_INVALID")

        end = datetime.fromisoformat(
            lease["authorized_end"].replace("Z", "+00:00")
        )
        if end.tzinfo is None or end.utcoffset() is None:
            raise ValueError("SUPERVISOR_AUTHORIZATION_INVALID")

        self.policy = SupervisorPolicy(
            end,
            heartbeat_timeout=heartbeat_timeout,
            monotonic_clock=clock,
            utc_clock=utc_clock,
        )
        self.controller_factory = controller_factory
        self.active_path = self.root / "active.json"
        self.heartbeat_path = self.root / (
            self.session_id + ".heartbeat.json"
        )
        self.status_path = self.root / (
            self.session_id + ".status.json"
        )
        self.last_sequence = -1
        self.obs_status = None
        self.error_code = None
        self.superseded = False

    def _is_active(self):
        try:
            data = json.loads(self.active_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return False

        return (
            isinstance(data, dict)
            and data.get("version") == 1
            and data.get("box") == self.config.box_id
            and data.get("session_id") == self.session_id
            and data.get("lease_id") == self.lease_id
        )

    def _read_heartbeat(self):
        try:
            raw = self.heartbeat_path.read_bytes()
            if len(raw) > 2048:
                return {}
            data = json.loads(raw)
        except (OSError, ValueError, TypeError):
            return {}

        if not isinstance(data, dict):
            return {}
        if (
            data.get("version") != 1
            or data.get("session_id") != self.session_id
            or data.get("lease_id") != self.lease_id
            or type(data.get("sequence")) is not int
            or data["sequence"] < 0
        ):
            return {}

        return data

    def _save_status(self):
        data = {
            "version": 1,
            "box": self.config.box_id,
            "session_id": self.session_id,
            "lease_id": self.lease_id,
            **self.policy.snapshot(),
            "last_heartbeat_sequence": self.last_sequence,
            "obs": self.obs_status,
            "error_code": self.error_code,
            "superseded": self.superseded,
            "observed_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            atomic_write_json(self.status_path, data)
            return True
        except OSError:
            return False

    def _stop_and_verify(self):
        controller = self.controller_factory(self.config)
        try:
            controller.connect()
            controller.stop_capture()
            status = controller.status()

            if (
                not isinstance(status, dict)
                or type(status.get("recording")) is not bool
                or type(status.get("streaming")) is not bool
            ):
                raise RuntimeError("AGENT_OBS_STATUS_INVALID")

            self.obs_status = {
                "recording": status["recording"],
                "streaming": status["streaming"],
            }
            if status["recording"] or status["streaming"]:
                raise RuntimeError("AGENT_OBS_STILL_ACTIVE")
        finally:
            try:
                controller.disconnect()
            except Exception:
                pass

    def tick(self):
        if not self._is_active():
            self.superseded = True
            self._save_status()
            return True

        if self.policy.stop_state == "confirmed":
            return True

        if self.policy.stop_state == "watching":
            hb = self._read_heartbeat()
            sequence = hb.get("sequence")

            if sequence is not None:
                if sequence > self.last_sequence:
                    self.last_sequence = sequence
                    self.policy.heartbeat()
                elif sequence < self.last_sequence:
                    self.policy.request_stop("AGENT_UNRESPONSIVE")

                if hb.get("stop_requested") is True:
                    self.policy.request_stop("AGENT_STOPPED")

            self.policy.evaluate(
                capture_fault=hb.get("capture_fault")
            )

        if self.policy.stop_state == "watching":
            # Mantener observable la edad del heartbeat durante la vigilancia.
            self._save_status()
            return False

        self._save_status()
        if not self.policy.executing():
            return False

        self._save_status()
        try:
            with supervisor_guard(self.root):
                if not self._is_active():
                    self.superseded = True
                    return True
                self._stop_and_verify()
        except Exception:
            self.error_code = "AGENT_OBS_STOP_FAILED"
            self.policy.failed()
        else:
            self.error_code = None
            self.policy.confirmed()

        saved = self._save_status()
        return saved and self.policy.stop_state == "confirmed"

    def run(self, interval=0.5):
        if interval <= 0:
            raise ValueError("SUPERVISOR_INTERVAL_INVALID")

        if not self._is_active() or not self._save_status():
            raise RuntimeError("SUPERVISOR_START_FAILED")

        while not self.tick():
            time.sleep(interval)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--lease", required=True)
    arguments = parser.parse_args()

    config = AgentConfig.from_env()
    IndependentSupervisor(config, arguments.lease).run()


if __name__ == "__main__":
    main()
