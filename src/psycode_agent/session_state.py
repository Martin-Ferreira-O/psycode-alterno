"""Fin físico local independiente de las confirmaciones y los envíos."""
import json
import threading
from datetime import datetime
from uuid import UUID

from .capture_observations import FAULT_LABELS
from .config import state_root
from .filesystem import atomic_write_json, private_directory, durable_replace, durable_unlink


_state_lock = threading.RLock()
_reasons = {"AUTHORIZATION_ENDED", "AGENT_STOPPED", "AGENT_INTERRUPTED",
            "RECOVERY_STOPPED", "DISK_LOW", "SHUTDOWN"}


class SessionState:
    def __init__(self, config, root=None):
        self.box = config.box_id
        self.root = (root if root is not None else state_root(config)) / self.box / "session-state"
        private_directory(self.root)

    def _read(self, path, session_id):
        data = json.loads(path.read_text(encoding="utf-8"))
        required = {"version", "box", "session_id", "capture_ended_at", "final_sequence", "reason_code"}
        if (not isinstance(data, dict) or not required <= data.keys()
                or data.get("version") != 1 or data.get("box") != self.box
                or data.get("session_id") != str(session_id)
                or (data.get("final_sequence") is not None and (
                    type(data["final_sequence"]) is not int or data["final_sequence"] < -1))
                or data.get("reason_code") not in _reasons
                or ("fault_code" in data and data["fault_code"] not in FAULT_LABELS)):
            raise ValueError("LOCAL_SESSION_STATE_INVALID")
        if datetime.fromisoformat(data["capture_ended_at"]).tzinfo is None:
            raise ValueError("LOCAL_SESSION_STATE_INVALID")
        return data

    def _quarantine(self, path):
        quarantine = self.root / "quarantine"
        private_directory(quarantine)
        target = quarantine / path.name
        if target.exists():
            from uuid import uuid4
            target = quarantine / (path.name + "." + str(uuid4()))
        durable_replace(path, target)

    def recover(self):
        with _state_lock:
            for part in sorted(self.root.glob("*.json.part")):
                try:
                    sid = str(UUID(part.name[:-10]))
                    candidate = self._read(part, sid)
                    destination = self.root / (sid + ".json")
                    if destination.exists():
                        try:
                            previous = self._read(destination, sid)
                        except (ValueError, TypeError, KeyError, AttributeError):
                            self._quarantine(destination)
                            previous = None
                        if previous is not None:
                            immutable = ("version", "box", "session_id", "capture_ended_at", "reason_code",
                                         "fault_code", "fault_detail")
                            if any(candidate.get(key) != previous.get(key) for key in immutable):
                                raise ValueError("LOCAL_SESSION_STATE_CONFLICT")
                            if previous["final_sequence"] is not None and candidate["final_sequence"] != previous["final_sequence"]:
                                raise ValueError("LOCAL_FINAL_SEQUENCE_CONFLICT")
                            if "receipt" in previous and "receipt" not in candidate and candidate["final_sequence"] == previous["final_sequence"]:
                                durable_unlink(part)
                                continue
                    durable_replace(part, destination)
                except (ValueError, TypeError, KeyError, AttributeError):
                    self._quarantine(part)

    def get(self, session_id):
        session_id = str(UUID(str(session_id)))
        self.recover()
        path = self.root / (session_id + ".json")
        if not path.exists():
            return None
        try:
            return self._read(path, session_id)
        except (ValueError, TypeError, KeyError, AttributeError):
            self._quarantine(path)
            return None

    def record(self, session_id, ended_at, final_sequence, reason_code, *, fault_code=None, fault_detail=None):
        with _state_lock:
            return self._record(session_id, ended_at, final_sequence, reason_code, fault_code, fault_detail)

    def _record(self, session_id, ended_at, final_sequence, reason_code, fault_code, fault_detail):
        session_id = str(UUID(str(session_id)))
        existing = self.get(session_id)
        if existing is not None:
            if existing["final_sequence"] is None and final_sequence is not None:
                existing["final_sequence"] = final_sequence
                existing.pop("receipt", None)
                atomic_write_json(self.root / (session_id + ".json"), existing)
            elif existing["final_sequence"] != final_sequence and final_sequence is not None:
                raise RuntimeError("LOCAL_FINAL_SEQUENCE_CONFLICT")
            return existing
        if (reason_code not in _reasons or (fault_code is not None and fault_code not in FAULT_LABELS)
                or ended_at.tzinfo is None or (final_sequence is not None and (
                type(final_sequence) is not int or final_sequence < -1))):
            raise ValueError("LOCAL_SESSION_STATE_INVALID")
        data = dict(version=1, box=self.box, session_id=session_id,
                    capture_ended_at=ended_at.isoformat(), final_sequence=final_sequence,
                    reason_code=reason_code)
        if fault_code is not None:
            data["fault_code"] = fault_code
        if fault_detail is not None:
            data["fault_detail"] = fault_detail
        atomic_write_json(self.root / (session_id + ".json"), data)
        return data

    def pending(self):
        result = []
        for path in sorted(self.root.glob("*.json")):
            try:
                data = self.get(path.stem)
            except (ValueError, TypeError, KeyError, RuntimeError, AttributeError):
                quarantine = self.root / "quarantine"
                private_directory(quarantine)
                durable_replace(path, quarantine / path.name)
                continue
            except OSError:
                continue
            if data is not None and "receipt" not in data:
                result.append(data)
        return result

    def mark_received(self, session_id, receipt, expected=None):
        with _state_lock:
            data = self.get(session_id)
            if data is None:
                raise RuntimeError("LOCAL_SESSION_STATE_MISSING")
            if expected is not None and data["final_sequence"] != expected["final_sequence"]:
                return False
            data["receipt"] = receipt
            atomic_write_json(self.root / (str(UUID(str(session_id))) + ".json"), data)
            return True
