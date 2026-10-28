"""Cliente WS con lector independiente, cola acotada y ACK durable."""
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
from .filesystem import private_directory, open_private
from .protocol import MAX_BYTES, decode, envelope, instant, identifier
from .config import state_root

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
            if exc.response.status_code in {500, 502, 503, 504}:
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
        hello = envelope("hello", {"agent_version": "1.0.0", "capabilities": ["audio.v1", "audio.v2", "agenda.excel.v1", "agenda.smile-json.v1"]})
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
        if set(p) != {"command_id", "session_id", "box", "kind", "scheduled_start", "scheduled_end"}:
            raise ControlRejected("INVALID_COMMAND")
        self._check_box(p["box"])
        command = Command(identifier(p["command_id"]), identifier(p["session_id"]), p["box"], p["kind"],
                          instant(p["scheduled_start"]), instant(p["scheduled_end"]))
        if command.kind not in {"inicio", "detencion"} or command.scheduled_end < command.scheduled_start or (command.kind == "inicio" and command.scheduled_end == command.scheduled_start):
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
        journal = state_root(self.config) / box / (str(command_id) + ".json")
        record = json.loads(journal.read_text())
        data = dict(command_id=str(command_id), session_id=record["session_id"], success=success,
                    occurred_at=(occurred_at or datetime.now(timezone.utc)).isoformat())
        if last_sequence is not None:
            data["last_sequence"] = last_sequence
        if error_code:
            data["error_code"] = error_code
        path = self._outbox / (str(command_id) + ".json")
        persist = not path.exists()
        if path.exists():
            saved = json.loads(path.read_text())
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
            temporary = path.with_suffix(".part")
            with os.fdopen(open_private(temporary, os.O_CREAT | os.O_TRUNC | os.O_WRONLY), "w") as f:
                json.dump(data, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temporary, path)
        result = self._request("command_ack", data, "command_receipt")
        if result.get("command_id") != str(command_id) or result.get("session", {}).get("session_id") != data["session_id"]:
            raise ControlRejected("INVALID_RECEIPT")
        path.unlink()
        return result["session"]

    def replay_acknowledgements(self):
        from .command_journal import CommandJournal
        journal = CommandJournal(state_root(self.config), self.config.box_id)
        for path in sorted(self._outbox.glob("*.json")):
            data = json.loads(path.read_text())
            result = self._request("command_ack", data, "command_receipt")
            if result.get("command_id") != data["command_id"] or result.get("session", {}).get("session_id") != data["session_id"]:
                raise ControlRejected("INVALID_RECEIPT")
            record = journal.get(data["command_id"])
            if record is not None and record["state"] == "executed" and data["success"]:
                record["state"] = "acknowledged"
                journal._write(data["command_id"], record)
            path.unlink()

    def heartbeat(self, box, session_id):
        self._check_box(box)
        return self._request("heartbeat", {"session_id": str(session_id)}, "heartbeat_receipt")

    def interrupted(self, box, session_id, *, error_code="AGENT_INTERRUPTED"):
        self._check_box(box)
        return self._request("interrupted", {"session_id": str(session_id), "error_code": error_code}, "interruption_receipt")

    def status(self, **diagnostics):
        return self._request("status", diagnostics, "state")

    def close(self):
        self._closed.set()
        if self.connection is not None:
            self.connection.close()
        if self._reader is not None and threading.current_thread() is not self._reader:
            self._reader.join(timeout=3)
        self.connection = None
