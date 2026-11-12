"""Registro persistente de ordenes del agente SCRUM-72."""

import json
import os
from datetime import datetime
from pathlib import Path
from uuid import UUID
from .boxes import is_box

from psycode_agent.filesystem import (private_directory, atomic_write_json, durable_replace,
                                      durable_unlink, open_private, file_mutation_lock)

class CommandJournal:
    """Conserva el estado de cada orden en archivos JSON."""

    def __init__(self, root, box_id):
        if not is_box(box_id):
            raise ValueError("Box invalido")

        self.root = Path(root) / box_id
        private_directory(self.root)

    def _path(self, command_id):
        command_id = UUID(str(command_id))
        return self.root / f"{command_id}.json"

    @staticmethod
    def _load(path):
        with os.fdopen(open_private(path, os.O_RDONLY), "r", encoding="utf-8") as stream:
            return json.load(stream)

    def _write(self, command_id, data):
        """Escritura atomica para evitar JSON parcialmente escrito."""
        path = self._path(command_id)
        with file_mutation_lock(path):
            if path.exists():
                current = self._load(path)
                rank = {"prepared": 0, "executed": 1, "acknowledged": 2}
                if (current.get("session_id") == data.get("session_id")
                        and rank.get(current.get("state"), -1) > rank.get(data.get("state"), -1)):
                    return
            atomic_write_json(path, data)

    @staticmethod
    def _validate(data, command_id, box):
        if (not isinstance(data, dict) or data.get("command_id") != str(command_id)
                or data.get("box") != box or data.get("kind") not in {"inicio", "detencion"}
                or data.get("state") not in {"prepared", "executed", "acknowledged"}
                or str(UUID(data["session_id"])) != data["session_id"]):
            raise ValueError("AGENT_JOURNAL_INVALID")
        duration = data.get("audio_chunk_duration")
        if duration is not None and (type(duration) is not int or duration < 10):
            raise ValueError("AGENT_JOURNAL_INVALID")
        if "audio_chunk_overlap" in data and (
                data["kind"] != "inicio" or duration is None
                or type(data["audio_chunk_overlap"]) is not int or data["audio_chunk_overlap"] != 0):
            raise ValueError("AGENT_JOURNAL_INVALID")
        for key in ("scheduled_start", "scheduled_end"):
            instant = datetime.fromisoformat(data[key])
            if instant.tzinfo is None or instant.utcoffset() is None:
                raise ValueError("AGENT_JOURNAL_INVALID")
        if "error_code" in data and (data["kind"] != "inicio" or data["state"] == "prepared"
                                     or data["error_code"] != "AGENT_START_FAILED"):
            raise ValueError("AGENT_JOURNAL_INVALID")
        if data["state"] != "prepared":
            instant = datetime.fromisoformat(data["occurred_at"])
            if instant.tzinfo is None or instant.utcoffset() is None:
                raise ValueError("AGENT_JOURNAL_INVALID")
            if data["kind"] == "detencion" and (type(data.get("last_sequence")) is not int
                                                  or data["last_sequence"] < -1):
                raise ValueError("AGENT_JOURNAL_INVALID")
        return data

    def _quarantine(self, path, data=None):
        folder = self.root / "quarantine"
        private_directory(folder)
        target = folder / path.name
        suffix = 0
        while target.exists():
            suffix += 1
            target = folder / f"{path.name}.{suffix}"
        durable_replace(path, target)
        # Un UUID legible permite bloquear solo esa sesión; nunca habilita captura.
        try:
            session_id = str(UUID(data["session_id"]))
        except (ValueError, KeyError, TypeError):
            return
        atomic_write_json(folder / f"{session_id}.blocked", {"session_id": session_id})

    @property
    def has_quarantined(self):
        return (self.root / "quarantine").exists() and any((self.root / "quarantine").iterdir())

    def recover(self):
        # Compatibilidad con temporales de versiones previas y el nombre actual.
        for path in sorted(self.root.glob("*.json.part")) + sorted(self.root.glob(".pending-*.tmp")):
            data = None
            try:
                data = self._load(path)
                cid = UUID(data["command_id"])
                self._validate(data, cid, self.root.name)
                destination = self._path(cid)
                if not destination.exists():
                    durable_replace(path, destination)
                    continue
                old = self._load(destination)
                self._validate(old, cid, self.root.name)
                if any(old.get(k) != data.get(k) for k in
                       ("command_id", "session_id", "box", "kind", "scheduled_start", "scheduled_end", "audio_chunk_duration", "audio_chunk_overlap")):
                    raise ValueError("AGENT_JOURNAL_CONFLICT")
                rank = {"prepared": 0, "executed": 1, "acknowledged": 2}
                if rank[data["state"]] > rank[old["state"]]:
                    if old["state"] != "prepared" and any(old.get(k) != data.get(k)
                            for k in ("occurred_at", "last_sequence", "error_code")):
                        raise ValueError("AGENT_JOURNAL_CONFLICT")
                    durable_replace(path, destination)
                else:
                    durable_unlink(path)
            except (ValueError, TypeError, KeyError, OSError) as exc:
                from .recovery import preserve_on_storage_failure
                preserve_on_storage_failure(exc)
                if path.exists():
                    self._quarantine(path, data)
        # Validar todas las entradas para que una corrupta no detenga otras sesiones.
        for _ in self._records():
            pass

    def get(self, command_id):
        path = self._path(command_id)
        if (self.root / "quarantine" / path.name).exists():
            raise RuntimeError("AGENT_JOURNAL_INVALID")
        if not path.exists():
            return None
        data = None
        try:
            data = self._load(path)
            return self._validate(data, UUID(str(command_id)), self.root.name)
        except (ValueError, TypeError, KeyError, OSError) as exc:
            from .recovery import preserve_on_storage_failure
            preserve_on_storage_failure(exc)
            self._quarantine(path, data)
            raise RuntimeError("AGENT_JOURNAL_INVALID") from exc

    def _records(self):
        for path in sorted(self.root.glob("*.json")):
            try:
                yield self.get(UUID(path.stem))
            except (RuntimeError, ValueError):
                if path.exists():
                    self._quarantine(path)


    def prepare(self, command):
        """Registra la intención antes de abrir el micrófono."""

        if command.box != self.root.name:
            raise ValueError("La orden pertenece a otro box")

        existing = self.get(command.command_id)

        if existing is not None:
            if (
                existing["session_id"] != str(command.session_id)
                or existing["kind"] != command.kind
                or existing.get("audio_chunk_duration") != command.audio_chunk_duration
                or existing.get("audio_chunk_overlap") != command.audio_chunk_overlap
            ):
                raise ValueError(
                    "El command_id ya pertenece a otra orden"
                )

            return existing

        data = {
            "command_id": str(command.command_id),
            "session_id": str(command.session_id),
            "box": command.box,
            "kind": command.kind,
            "state": "prepared",
            "occurred_at": None,
            "last_sequence": None,
            "scheduled_start": command.scheduled_start.isoformat(),
            "scheduled_end": command.scheduled_end.isoformat(),
        }

        if command.audio_chunk_duration is not None:
            data["audio_chunk_duration"] = command.audio_chunk_duration
        if command.audio_chunk_overlap is not None:
            data["audio_chunk_overlap"] = command.audio_chunk_overlap
        self._write(command.command_id, data)
        return data

    def mark_executed(
        self,
        command,
        occurred_at,
        last_sequence=None,
        *,
        error_code=None,
    ):
        """Persiste el resultado local que se confirmará al servidor."""

        data = self.get(command.command_id)

        if data is None:
            raise RuntimeError("La orden no fue preparada")

        if (
            data["session_id"] != str(command.session_id)
            or data["kind"] != command.kind
            or data["box"] != command.box
        ):
            raise ValueError("La orden no coincide con el registro")

        if occurred_at.tzinfo is None:
            raise ValueError("occurred_at requiere zona horaria")

        if command.kind == "detencion":
            if (
                not isinstance(last_sequence, int)
                or isinstance(last_sequence, bool)
                or last_sequence < -1
            ):
                raise ValueError(
                    "La detencion requiere last_sequence valido"
                )
        elif last_sequence is not None:
            raise ValueError(
                "El inicio no debe declarar last_sequence"
            )

        if error_code is not None and (command.kind != "inicio" or error_code != "AGENT_START_FAILED"):
            raise ValueError("AGENT_JOURNAL_INVALID")

        timestamp = occurred_at.isoformat()

        if data["state"] != "prepared":
            if (
                data["occurred_at"] != timestamp
                or data["last_sequence"] != last_sequence
                or data.get("error_code") != error_code
            ):
                raise ValueError(
                    "La ejecucion ya tiene otros datos registrados"
                )

            return data

        data["state"] = "executed"
        data["occurred_at"] = timestamp
        data["last_sequence"] = last_sequence
        if error_code is not None:
            data["error_code"] = error_code

        self._write(command.command_id, data)
        return data

    def mark_acknowledged(self, command):
        """Registra una confirmacion exitosa del backend."""

        data = self.get(command.command_id)

        if data is None:
            raise RuntimeError("La orden no fue preparada")

        if (
            data["session_id"] != str(command.session_id)
            or data["kind"] != command.kind
            or data["box"] != command.box
        ):
            raise ValueError("La orden no coincide con el registro")

        if data["state"] == "prepared":
            raise RuntimeError(
                "No se puede confirmar una orden sin ejecucion"
            )

        if data["state"] == "acknowledged":
            return data

        data["state"] = "acknowledged"

        self._write(command.command_id, data)
        return data

    def has_start(self, session_id):
        return any(data["session_id"] == str(session_id) and data["kind"] == "inicio"
                   for data in self._records())

    def start_confirmed(self, session_id):
        """Solo un inicio con ACK durable habilita los envíos de esa sesión."""
        session_id = str(UUID(str(session_id)))
        records = list(self._records())
        if (self.root / "quarantine" / f"{session_id}.blocked").exists():
            return False
        for data in records:
            if (isinstance(data, dict)
                    and data.get("box") == self.root.name
                    and data.get("session_id") == session_id
                    and data.get("kind") == "inicio"
                    and not data.get("error_code")
                    and data.get("state") == "acknowledged"):
                return True
        return False

    def stop_requested(self, session_id):
        """Una intención central de corte impide reabrir la misma sesión."""
        session_id = str(UUID(str(session_id)))
        if (self.root / "quarantine" / f"{session_id}.blocked").exists():
            return True
        for data in self._records():
            if (isinstance(data, dict)
                    and data.get("box") == self.root.name
                    and data.get("session_id") == session_id
                    and data.get("kind") == "detencion"):
                return True
        return False

    def pending_start_failures(self):
        from .domain import Command

        for data in self._records():
            if data.get("error_code") and data["state"] == "executed":
                command = Command(UUID(data["command_id"]), UUID(data["session_id"]),
                    data["box"], data["kind"], datetime.fromisoformat(data["scheduled_start"]),
                    datetime.fromisoformat(data["scheduled_end"]), data.get("audio_chunk_duration"),
                    data.get("audio_chunk_overlap"))
                yield command, data

    def unresolved_sessions(self):
        """Identifica sesiones persistidas sin una detencion ejecutada."""

        records = list(self._records())

        # Una detención ejecutada indica que el micrófono ya se cerró.
        completed_sessions = {
            record["session_id"]
            for record in records
            if record["kind"] == "detencion"
            and record["state"] in ("executed", "acknowledged")
        }

        unresolved = []

        for record in records:
            if record["session_id"] in completed_sessions or record.get("error_code"):
                continue

            if (
                record["kind"] == "inicio"
                or (
                    record["kind"] == "detencion"
                    and record["state"] == "prepared"
                )
            ):
                unresolved.append(
                    {
                        "session_id": record["session_id"],
                        "command_id": record["command_id"],
                        "kind": record["kind"],
                        "state": record["state"],
                    }
                )

        return unresolved
