"""Cliente WS con lector independiente, cola acotada y ACK durable."""
from importlib.metadata import version
import json
import os
import queue
import random
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID
from websockets.sync.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus
from .domain import Command
from .filesystem import private_directory, open_private, atomic_write_json, durable_unlink, durable_replace
from .protocol import MAX_BYTES, decode, envelope, instant, identifier
from .config import state_root
from .smile_check import CAPABILITY as SMILE_CHECK_CAPABILITY

class ControlRejected(RuntimeError):
    pass

class WebSocketControl:
    def __init__(self, config):
        self.config = config
        self.connection = None
        self.ready = None
        self._commands = {}
        self._requests = {}
        self._lock = threading.RLock()
        self._reader = None
        self._error = None
        self._closed = threading.Event()
        self.on_stop = None
        self._outbox = state_root(config) / config.box_id / "ack-outbox"
        private_directory(self._outbox)

    def _check_box(self, box):
        if box != self.config.box_id:
            raise ValueError("BOX_FORBIDDEN")

    def open(self):
        try:
            return self._open()
        except InvalidStatus as exc:
            self.close()
            if exc.response.status_code in {408, 425, 429, 500, 502, 503, 504}:
                raise ConnectionError("CONTROL_SERVER_UNAVAILABLE") from None
            raise ControlRejected("CONTROL_HANDSHAKE_REJECTED") from None
        except (ConnectionClosed, EOFError):
            self.close()
            raise ConnectionError("CONTROL_DISCONNECTED") from None
        except BaseException:
            self.close()
            raise

    def _open(self):
        self._closed.clear()
        self._error = None
        self.connection = connect(self.config.websocket_url,
            additional_headers={"Authorization": "Agent " + self.config.agent_token},
            open_timeout=self.config.http_timeout, close_timeout=2,
            max_size=MAX_BYTES, max_queue=16, ping_interval=20, ping_timeout=20, proxy=None)
        hello = envelope("hello", {"agent_version": version("psycode-agent"), "capabilities": [
            "audio.v1", "audio.v2", "audio.chunk-config.v1", "audio.chunk-config.v2", "agenda.excel.v1", "agenda.smile-json.v1", SMILE_CHECK_CAPABILITY,
        ]})
        self.connection.send(json.dumps(hello))
        message = decode(self.connection.recv(timeout=self.config.http_timeout))
        if message["type"] != "ready" or message.get("correlation_id") != hello["message_id"]:
            self.close()
            raise ControlRejected("PROTOCOL_INCOMPATIBLE")
        self.ready = message["payload"]
        if self.ready["box"] != self.config.box_id:
            self.close()
            raise ControlRejected("BOX_FORBIDDEN")
        skew = abs((instant(self.ready["server_time"]) - datetime.now(timezone.utc)).total_seconds())
        if skew > self.config.max_clock_skew:
            self.close()
            raise ControlRejected("CLOCK_SKEW")
        self._reader = threading.Thread(target=self._receive, name="control-reader", daemon=True)
        self._reader.start()
        self.replay_acknowledgements()
        self.sync()
        return self.ready

    def _put_command(self, p):
        required = {"command_id", "session_id", "box", "kind", "scheduled_start", "scheduled_end"}
        if not required <= p.keys() or p.keys() - required - {"audio_chunk_duration", "audio_chunk_overlap"}:
            raise ControlRejected("INVALID_COMMAND")
        self._check_box(p["box"])
        command = Command(identifier(p["command_id"]), identifier(p["session_id"]), p["box"], p["kind"],
                          instant(p["scheduled_start"]), instant(p["scheduled_end"]), p.get("audio_chunk_duration"), p.get("audio_chunk_overlap"))
        if command.kind not in {"inicio", "detencion"} or command.scheduled_end < command.scheduled_start or (command.kind == "inicio" and command.scheduled_end == command.scheduled_start):
            raise ControlRejected("INVALID_COMMAND")
        if "audio_chunk_duration" in p:
            import math
            duration = command.audio_chunk_duration
            limit = max(10, math.ceil((command.scheduled_end - command.scheduled_start).total_seconds()))
            if (not self.ready or not {"audio.chunk-config.v1", "audio.chunk-config.v2"}.intersection(self.ready.get("capabilities", []))
                    or command.kind != "inicio" or type(duration) is not int or not 10 <= duration <= limit):
                raise ControlRejected("INVALID_COMMAND")
        if "audio_chunk_overlap" in p:
            if (not self.ready or "audio.chunk-config.v2" not in self.ready.get("capabilities", [])
                    or command.kind != "inicio" or command.audio_chunk_duration is None
                    or type(command.audio_chunk_overlap) is not int or command.audio_chunk_overlap != 0):
                raise ControlRejected("INVALID_COMMAND")
        with self._lock:
            if len(self._commands) >= 64 and command.command_id not in self._commands:
                raise ControlRejected("CONTROL_QUEUE_FULL")
            self._commands[command.command_id] = command
        if command.kind == "detencion" and self.on_stop is not None:
            self.on_stop(command)

    def _receive(self):
        try:
            while not self._closed.is_set():
                m = decode(self.connection.recv())
                if m["type"] == "command":
                    self._put_command(m["payload"])
                else:
                    with self._lock:
                        waiter = self._requests.get(m.get("correlation_id"))
                    if waiter is not None:
                        waiter.put_nowait(m)
                    elif m["type"] == "error":
                        raise ControlRejected(m["payload"].get("code", "CONTROL_REJECTED"))
        except Exception as exc:
            self._error = exc
            with self._lock:
                for waiter in self._requests.values():
                    try:
                        waiter.put_nowait(None)
                    except queue.Full:
                        pass

    def _request(self, kind, payload, expected):
        if self._error is not None or self.connection is None:
            raise ConnectionError("CONTROL_DISCONNECTED") from self._error
        m = envelope(kind, payload)
        waiter = queue.Queue(maxsize=1)
        with self._lock:
            if len(self._requests) >= 32:
                raise ConnectionError("CONTROL_QUEUE_FULL")
            self._requests[m["message_id"]] = waiter
        try:
            self.connection.send(json.dumps(m))
            result = waiter.get(timeout=self.config.http_timeout)
            if result is None:
                raise ConnectionError("CONTROL_DISCONNECTED")
            if result["type"] == "error":
                raise ControlRejected(result["payload"].get("code", "CONTROL_REJECTED"))
            if result["type"] != expected:
                raise ControlRejected("INVALID_RECEIPT")
            return result["payload"]
        except queue.Empty:
            raise TimeoutError("CONTROL_RECEIPT_TIMEOUT") from None
        except ConnectionClosed:
            raise ConnectionError("CONTROL_DISCONNECTED") from None
        finally:
            with self._lock:
                self._requests.pop(m["message_id"], None)

    def sync(self):
        result = self._request("sync", {}, "state")
        with self._lock:
            self._commands.clear()
            for command in result["commands"]:
                self._put_command(command)
        return result

    def commands(self, box):
        self._check_box(box)
        if self._error is not None:
            raise ConnectionError("CONTROL_DISCONNECTED") from self._error
        with self._lock:
            orders = sorted(self._commands.values(), key=lambda c: (c.kind != "detencion", c.scheduled_start))
            self._commands.clear()
        return tuple(orders)

    def acknowledge(self, box, command_id, *, success=True, last_sequence=None, error_code="", occurred_at=None):
        self._check_box(box)
        # Obtener session_id de la orden durable; no adivinar desde una sesión global.
        from .command_journal import CommandJournal
        record = CommandJournal(state_root(self.config), box).get(command_id)
        if record is None:
            raise RuntimeError("AGENT_JOURNAL_INVALID")
        data = dict(command_id=str(command_id), session_id=record["session_id"], success=success,
                    occurred_at=(occurred_at or datetime.now(timezone.utc)).isoformat())
        if last_sequence is not None:
            data["last_sequence"] = last_sequence
        if error_code:
            data["error_code"] = error_code
        self._validate_ack_record(data, record)
        path = self._outbox / (str(command_id) + ".json")
        persist = not path.exists()
        if path.exists():
            try:
                saved = self._read_ack(path)
                self._validate_ack_record(saved, record)
            except (ValueError, KeyError, TypeError, RuntimeError):
                self._quarantine_ack(path)
                saved = data
                persist = True
            if saved != data:
                if saved["success"] is False and success:
                    result = self._request("command_ack", saved, "command_receipt")
                    if (result.get("command_id") != str(command_id)
                            or result.get("session", {}).get("session_id") != saved["session_id"]):
                        raise ControlRejected("INVALID_RECEIPT")
                    # El resultado nuevo debe sobrevivir si se pierde su respuesta.
                    persist = True
                else:
                    data = saved
        if persist:
            atomic_write_json(path, data)
        result = self._request("command_ack", data, "command_receipt")
        if result.get("command_id") != str(command_id) or result.get("session", {}).get("session_id") != data["session_id"]:
            raise ControlRejected("INVALID_RECEIPT")
        self._confirm_local(data)
        durable_unlink(path)
        return result["session"]

    @staticmethod
    def _validate_ack_record(data, record):
        if record is None or record["session_id"] != data["session_id"]:
            raise ValueError("AGENT_ACK_INVALID")
        if record.get("error_code"):
            if (data["success"] or data.get("error_code") != record["error_code"]
                    or instant(record["occurred_at"]) != instant(data["occurred_at"])
                    or data.get("last_sequence") is not None):
                raise ValueError("AGENT_ACK_CONFLICT")
            return
        if data["success"]:
            if (record["state"] not in {"executed", "acknowledged"}
                    or instant(record["occurred_at"]) != instant(data["occurred_at"])
                    or record.get("last_sequence") != data.get("last_sequence")
                    or data.get("error_code")):
                raise ValueError("AGENT_ACK_CONFLICT")
        elif data.get("last_sequence") is not None or data.get("error_code", "") not in {
                "", "AGENT_START_FAILED", "AGENT_STOP_FAILED", "AGENT_INTERRUPTED",
                "AGENT_UNAVAILABLE", "SESSION_ABANDONED", "FINAL_SEQUENCE_TIMEOUT"}:
            raise ValueError("AGENT_ACK_INVALID")

    def _confirm_local(self, data):
        from .command_journal import CommandJournal
        journal = CommandJournal(state_root(self.config), self.config.box_id)
        record = journal.get(data["command_id"])
        self._validate_ack_record(data, record)
        if (data["success"] or record.get("error_code")) and record["state"] in {"executed", "acknowledged"}:
            if (instant(record["occurred_at"]) != instant(data["occurred_at"])
                    or record.get("last_sequence") != data.get("last_sequence")):
                raise RuntimeError("AGENT_ACK_CONFLICT")
            # Cerrar la ventana: el ACK local sobrevive ANTES de borrar el outbox.
            record["state"] = "acknowledged"
            journal._write(data["command_id"], record)

    def _read_ack(self, path):
        from .recovery import read_json
        data = read_json(path)
        required = {"command_id", "session_id", "success", "occurred_at"}
        if (not isinstance(data, dict) or not required <= data.keys()
                or data.keys() - required - {"last_sequence", "error_code"}
                or type(data["success"]) is not bool
                or str(identifier(data["command_id"])) != path.stem):
            raise ValueError("AGENT_ACK_INVALID")
        identifier(data["session_id"])
        instant(data["occurred_at"])
        return data

    def _quarantine_ack(self, path):
        target = self._outbox / "quarantine"
        private_directory(target)
        destination = target / path.name
        suffix = 0
        while destination.exists():
            suffix += 1
            destination = target / f"{path.name}.{suffix}"
        durable_replace(path, destination)

    def replay_acknowledgements(self):
        # Recuperar publicaciones completas de outbox antiguas y actuales.
        for part in sorted(self._outbox.glob("*.part")):
            destination = part.with_name(part.name[:-5] if part.name.endswith(".json.part")
                                          else part.stem + ".json")
            if not destination.exists():
                try:
                    data = json.loads(part.read_text(encoding="utf-8"))
                    if str(identifier(data["command_id"])) != destination.stem:
                        raise ValueError("AGENT_ACK_INVALID")
                    durable_replace(part, destination)
                except (ValueError, KeyError, TypeError):
                    self._quarantine_ack(part)
        for path in sorted(self._outbox.glob("*.json")):
            try:
                data = self._read_ack(path)
                from .command_journal import CommandJournal
                record = CommandJournal(state_root(self.config), self.config.box_id).get(data["command_id"])
                self._validate_ack_record(data, record)
            except (ValueError, KeyError, TypeError, RuntimeError):
                self._quarantine_ack(path)
                continue
            result = self._request("command_ack", data, "command_receipt")
            if result.get("command_id") != data["command_id"] or result.get("session", {}).get("session_id") != data["session_id"]:
                raise ControlRejected("INVALID_RECEIPT")
            self._confirm_local(data)
            durable_unlink(path)

    def heartbeat(self, box, session_id):
        self._check_box(box)
        return self._request("heartbeat", {"session_id": str(session_id)}, "heartbeat_receipt")

    def interrupted(self, box, session_id, *, error_code="AGENT_INTERRUPTED"):
        self._check_box(box)
        return self._request("interrupted", {"session_id": str(session_id), "error_code": error_code}, "interruption_receipt")

    def status(self, **diagnostics):
        # La autonomía es opcional, pero el contrato no admite null. El monitor
        # puede desconocerla tras un fallo de disco; conservar el aviso DISK_LOW.
        if diagnostics.get("remaining_seconds") is None:
            diagnostics.pop("remaining_seconds", None)
        return self._request("status", diagnostics, "state")

    def close(self):
        self._closed.set()
        if self.connection is not None:
            self.connection.close()
        if self._reader is not None and threading.current_thread() is not self._reader:
            self._reader.join(timeout=3)
        self.connection = None
