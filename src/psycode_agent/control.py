"""Cliente WS con lector independiente, cola acotada y ACK durable."""
from importlib.metadata import version
import json
import asyncio
from concurrent.futures import CancelledError as concurrent_cancelled
import math
import os
import ssl
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit
import certifi
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus
from .control_transport import ControlTransport
from .domain import Command
from .filesystem import private_directory, atomic_write_json, durable_unlink, durable_replace
from .protocol import MAX_BYTES, configuration, decode, envelope, instant, identifier
from .config import state_root
from .config import (configuration_journal, configuration_values, stage_configuration, apply_configuration, configured)
from .protocol import CONFIG_CAPABILITY
from .smile_check import CAPABILITY as SMILE_CHECK_CAPABILITY
from .smile_profile import CAPABILITY as SMILE_CONFIG_CAPABILITY

class ControlRejected(RuntimeError):
    def __init__(self, code, *, recoverable=False, correlated=False, configuration=None):
        super().__init__(code)
        self.recoverable = recoverable
        self.correlated = correlated
        self.configuration = configuration


class ControlUnavailable(ConnectionError):
    def __init__(self, code, retry_after=0):
        super().__init__(code)
        self.retry_after = retry_after


class AckRejected(ControlRejected):
    """El servidor rechazó una orden; las otras siguen siendo utilizables."""


@dataclass(frozen=True)
class ControlClock:
    utc: datetime
    tick: float
    uncertainty: float

    def at(self, tick):
        return self.utc + timedelta(seconds=tick - self.tick)


@dataclass
class _Connection:
    transport: ControlTransport
    socket: object = None
    ready: dict = None
    clock: ControlClock = None
    usable: bool = False
    error: Exception = None
    commands: dict = field(default_factory=dict)
    requests: dict = field(default_factory=dict)
    observed_at: dict = field(default_factory=dict)
    configuration: dict = None


class WebSocketControl:
    def __init__(self, config):
        self.config = config
        self._active = None
        self.ready = None
        self._commands = {}
        self._stops = {}
        self._lock = threading.RLock()
        self._ack_lock = threading.RLock()
        self.stop_event = None
        self.on_stop = None
        self.last_status = 0
        self._ack_retry_at = {}
        self._last_replay = 0
        self.phase = "connecting"
        self._configuration_reported = None
        self._configuration_received = None
        self.configuration_pending = False
        self.yield_replaced_lease = False
        self._outbox = state_root(config) / config.box_id / "ack-outbox"
        private_directory(self._outbox)

    @property
    def connection(self):
        with self._lock:
            ctx = self._active
            return ctx.socket if ctx is not None and ctx.usable else None

    @property
    def _error(self):
        with self._lock:
            return self._active.error if self._active is not None else None

    @property
    def clock_reference(self):
        with self._lock:
            ctx = self._active
            return ctx.clock if ctx is not None and ctx.usable and ctx.error is None else None

    def command_clock(self, command, tick):
        with self._lock:
            ctx = self._active
            if ctx is None or not ctx.usable or ctx.error is not None:
                raise ConnectionError("CONTROL_DISCONNECTED")
            now = ctx.clock.at(tick)
            observed = ctx.observed_at.get(command.command_id)
            if observed is None and command.kind == "inicio":
                from .command_journal import CommandJournal
                if CommandJournal(state_root(self.config), self.config.box_id).get(command.command_id) is None:
                    raise AckRejected("CONTROL_COMMAND_STALE")
            return max(now, observed or now), now + timedelta(seconds=ctx.clock.uncertainty)

    def _check_box(self, box):
        if box != self.config.box_id:
            raise ValueError("BOX_FORBIDDEN")

    def open(self):
        self.close()
        ctx = _Connection(ControlTransport())
        with self._lock:
            self._active = ctx
        try:
            self.phase = "connecting"
            self._wait(ctx, self._negotiate(ctx))
            self.phase = "sync"
            self._request("sync", {}, "state", ctx=ctx)
            with self._lock:
                if self._active is not ctx or ctx.error is not None:
                    raise ConnectionError("CONTROL_DISCONNECTED") from ctx.error
                ctx.usable = True
                self.ready = ctx.ready
                self.last_status = 0
            self.replay_acknowledgements()
            self.phase = "ready"
            return ctx.ready
        except InvalidStatus as exc:
            self.close()
            status = exc.response.status_code
            headers = getattr(exc.response, "headers", {})
            if status == 401 and headers.get("X-Psycode-Control-Error") == "CREDENTIAL_INVALID":
                raise ControlRejected("CONTROL_CREDENTIAL_INVALID") from None
            if status == 404:
                raise ControlRejected("CONTROL_ROUTE_NOT_FOUND") from None
            if status == 429:
                retry = headers.get("Retry-After", "")
                try:
                    delay = int(retry)
                except (ValueError, TypeError):
                    try:
                        delay = (parsedate_to_datetime(retry) - datetime.now(timezone.utc)).total_seconds()
                    except (ValueError, TypeError, OverflowError):
                        delay = 0
                raise ControlUnavailable("CONTROL_RATE_LIMITED", max(0, delay)) from None
            raise ControlUnavailable("CONTROL_HTTP_" + str(status)) from None
        except ssl.SSLCertVerificationError as exc:
            self.close()
            raise ControlUnavailable("CONTROL_TLS_CERTIFICATE_INVALID") from exc
        except ssl.SSLError as exc:
            self.close()
            raise ControlUnavailable("CONTROL_TLS_ERROR") from exc
        except (ConnectionClosed, EOFError) as exc:
            self.close()
            raise self._closed_error(exc) from None
        except (InvalidHandshake, ValueError, KeyError, TypeError):
            self.close()
            raise ControlUnavailable("CONTROL_INVALID_HANDSHAKE") from None
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _closed_error(exc):
        code = getattr(getattr(exc, "rcvd", None), "code", None)
        if code == 4401:
            return ControlRejected("CONTROL_CREDENTIAL_INVALID")
        if code == 4409:
            return ControlUnavailable("CONNECTION_REPLACED", retry_after=120)
        return ConnectionError("CONTROL_DISCONNECTED")

    def _wait(self, ctx, coroutine):
        try:
            future = ctx.transport.submit(coroutine)
        except RuntimeError:
            coroutine.close()
            raise ConnectionError("CONTROL_DISCONNECTED") from None
        return ctx.transport.result(future, self.config.http_timeout, self.stop_event)

    def _tls_context(self):
        try:
            ca_file = getattr(self.config, "control_ca_file", "")
            ca_path = None
            if not ca_file:
                ca_file = os.environ.get("SSL_CERT_FILE") or certifi.where()
                ca_path = os.environ.get("SSL_CERT_DIR") or None
            # Un cafile explícito evita importar intermediarios vencidos de CA/ROOT
            # de Windows. CONTROL_CA_FILE conserva su bundle privado exclusivo.
            return ssl.create_default_context(cafile=ca_file, capath=ca_path)
        except (OSError, ValueError) as exc:
            raise ControlUnavailable("CONTROL_CA_INVALID") from exc

    async def _negotiate(self, ctx):
        proxy = getattr(self.config, "control_proxy", "direct")
        tls = {"ssl": self._tls_context()} if urlsplit(self.config.websocket_url).scheme == "wss" else {}
        ctx.socket = await ctx.transport.open(self.config.websocket_url,
            additional_headers={"Authorization": "Agent " + self.config.agent_token},
            open_timeout=self.config.http_timeout, close_timeout=2,
            max_size=MAX_BYTES, max_queue=16, ping_interval=20, ping_timeout=20,
            proxy=True if proxy == "system" else None, **tls)
        with self._lock:
            if self._active is not ctx:
                raise ConnectionError("CONTROL_DISCONNECTED")
            self.phase = "handshake"
        capabilities = ["audio.v1", "audio.v2", "audio.chunk-config.v1", "audio.chunk-config.v2",
                        "agenda.excel.v1", "agenda.smile-json.v1", SMILE_CHECK_CAPABILITY, SMILE_CONFIG_CAPABILITY, CONFIG_CAPABILITY]
        if self.yield_replaced_lease:
            capabilities.append("control.yield-replaced.v1")
        hello = envelope("hello", {"agent_version": version("psycode-agent"), "capabilities": capabilities})
        before = time.monotonic()
        await ctx.socket.send(json.dumps(hello))
        raw = await ctx.socket.recv()
        after = time.monotonic()
        message = decode(raw)
        if message["type"] == "error":
            raise self._rejection(message)
        if message["type"] != "ready" or message.get("correlation_id") != hello["message_id"]:
            raise ControlRejected("PROTOCOL_INCOMPATIBLE")
        ctx.ready = message["payload"]
        capabilities = ctx.ready["capabilities"]
        if not isinstance(capabilities, list) or len(capabilities) > 32 or any(
                not isinstance(value, str) or len(value) > 64 for value in capabilities):
            raise ControlRejected("INVALID_READY")
        if ctx.ready["box"] != self.config.box_id:
            raise ControlRejected("BOX_FORBIDDEN")
        interval = ctx.ready["heartbeat_interval"]
        if type(interval) not in (int, float) or not math.isfinite(interval) or interval <= 0:
            raise ControlRejected("INVALID_READY")
        server_time = instant(ctx.ready["server_time"])
        rtt = after - before
        skew = abs((server_time - datetime.now(timezone.utc)).total_seconds() + rtt / 2)
        if skew > self.config.max_clock_skew + rtt / 2:
            raise ControlRejected("CLOCK_SKEW")
        # ready se fechó entre ambos ticks. Usar el extremo inferior para
        # las marcas UTC y el superior para calcular el fin de autorización.
        ctx.clock = ControlClock(server_time, after, rtt)
        asyncio.create_task(self._receive(ctx))

    @staticmethod
    def _rejection(message):
        data = message["payload"]
        code = data.get("code", "")
        if not isinstance(code, str) or not code.isascii() or not code.isidentifier() or not code.isupper() or len(code) > 64:
            code = "CONTROL_REJECTED"
        return ControlRejected(code, recoverable=data.get("recoverable") is True,
                               correlated="correlation_id" in message,
                               configuration=data.get("configuration") if code == "CONFIG_VERSION_CONFLICT" else None)

    def _put_command(self, p, ctx=None, sent_at=None):
        ready = ctx.ready if ctx is not None else self.ready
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
            if (not ready or not {"audio.chunk-config.v1", "audio.chunk-config.v2"}.intersection(ready.get("capabilities", []))
                    or command.kind != "inicio" or type(duration) is not int or not 10 <= duration <= limit):
                raise ControlRejected("INVALID_COMMAND")
        if "audio_chunk_overlap" in p:
            if (not ready or "audio.chunk-config.v2" not in ready.get("capabilities", [])
                    or command.kind != "inicio" or command.audio_chunk_duration is None
                    or type(command.audio_chunk_overlap) is not int or command.audio_chunk_overlap != 0):
                raise ControlRejected("INVALID_COMMAND")
        with self._lock:
            if ctx is not None and (self._active is not ctx or ctx.error is not None):
                return
            commands = ctx.commands if ctx is not None else self._commands
            if len(commands) >= 64 and command.command_id not in commands:
                if command.kind == "inicio":
                    return  # El servidor reentrega; los cortes tienen prioridad.
                start = next((key for key, item in commands.items() if item.kind == "inicio"), None)
                if start is not None:
                    commands.pop(start)
                else:
                    commands.pop(next(iter(commands)))
            commands[command.command_id] = command
            if ctx is not None and command.kind == "inicio":
                ctx.observed_at[command.command_id] = sent_at
                if len(ctx.observed_at) > 128:
                    ctx.observed_at.pop(next(iter(ctx.observed_at)))
            if command.kind == "detencion":
                self._stops[command.command_id] = command
                if len(self._stops) > 64:
                    self._stops.pop(next(iter(self._stops)))
                if self.on_stop is not None:
                    self.on_stop(command)

    async def _receive(self, ctx):
        try:
            async for raw in ctx.socket:
                m = decode(raw)
                with self._lock:
                    if self._active is not ctx or ctx.error is not None:
                        return
                    if m["type"] == "command":
                        self._put_command(m["payload"], ctx, instant(m["sent_at"]))
                        continue
                    if m["type"] == "config_sync":
                        if CONFIG_CAPABILITY not in ctx.ready["capabilities"]:
                            raise ControlRejected("PROTOCOL_INCOMPATIBLE")
                        incoming = m["payload"]
                        if type(incoming.get("version")) is not int:
                            raise ControlRejected("INVALID_CONFIGURATION")
                        if ctx.configuration is None or incoming["version"] >= ctx.configuration["version"]:
                            ctx.configuration = incoming
                        continue
                    correlation = m.get("correlation_id")
                    request = ctx.requests.get(correlation)
                    if request is not None:
                        kind, waiter = request
                        if m["type"] == "state" and kind == "sync":
                            ctx.commands.clear()
                            ctx.observed_at.clear()
                            for command in m["payload"]["commands"]:
                                self._put_command(command, ctx, instant(m["sent_at"]))
                        if not waiter.done():
                            waiter.set_result(m)
                    elif m["type"] == "error" and correlation is None:
                        raise self._rejection(m)
            self._invalidate(ctx, ConnectionError("CONTROL_DISCONNECTED"))
        except ConnectionClosed as exc:
            self._invalidate(ctx, self._closed_error(exc))
        except Exception as exc:
            self._invalidate(ctx, exc)

    def _invalidate(self, ctx, exc):
        with self._lock:
            if ctx.error is None:
                ctx.error = exc
            if self._active is ctx and str(exc) == "CONNECTION_REPLACED":
                self.yield_replaced_lease = True
            ctx.usable = False
        ctx.transport.abort()

    async def _exchange(self, ctx, message, expected):
        if ctx.error is not None:
            raise ctx.error
        waiter = asyncio.get_running_loop().create_future()
        with self._lock:
            if self._active is not ctx or len(ctx.requests) >= 32:
                raise ConnectionError("CONTROL_DISCONNECTED")
            ctx.requests[message["message_id"]] = (message["type"], waiter)
        try:
            await ctx.socket.send(json.dumps(message))
            result = await waiter
            if result["type"] == "error":
                raise self._rejection(result)
            if result["type"] != expected:
                raise ControlUnavailable("INVALID_RECEIPT")
            return result["payload"]
        finally:
            with self._lock:
                ctx.requests.pop(message["message_id"], None)

    def _request(self, kind, payload, expected, *, ctx=None):
        with self._lock:
            active = self._active
            if ctx is None:
                ctx = active
                if ctx is not None and ctx.error is not None:
                    self._raise_connection_error(ctx.error)
                if ctx is None or not ctx.usable:
                    raise ConnectionError("CONTROL_DISCONNECTED")
            if ctx is not active:
                raise ConnectionError("CONTROL_DISCONNECTED")
        try:
            return self._wait(ctx, self._exchange(ctx, envelope(kind, payload), expected))
        except concurrent_cancelled:
            self._raise_connection_error(ctx.error)
        except (TimeoutError, ConnectionClosed, ControlUnavailable) as exc:
            if isinstance(exc, ConnectionClosed):
                exc = self._closed_error(exc)
            self._invalidate(ctx, exc)
            raise exc from None

    @staticmethod
    def _raise_connection_error(exc):
        if isinstance(exc, (ControlRejected, ConnectionError)):
            if str(exc) == "CONNECTION_REPLACED":
                raise ControlUnavailable("CONNECTION_REPLACED", retry_after=120) from None
            raise exc
        raise ConnectionError("CONTROL_DISCONNECTED") from exc

    def sync(self):
        return self._request("sync", {}, "state")

    def _matches_configuration_report(self, ctx, state):
        report = self._configuration_reported
        return report is not None and report[0] is ctx and report[1:] == (state["local_revision"], state["effective"])

    def _reconcile_configuration(self, config, snapshot, conflict, install, *, capturing):
        # Only an authenticated, newer effective version can supersede this
        # local revision. A divergent revision needs an explicit resolution.
        if capturing or not isinstance(conflict, dict) or set(conflict) != {
            "version", "local_revision", "effective_config", "source"
        }:
            return None
        version, revision = conflict["version"], conflict["local_revision"]
        if (conflict["source"] != "remote"
                or type(version) is not int or not snapshot["remote_version"] < version <= 9223372036854775806
                or type(revision) is not int or revision != snapshot["local_revision"]):
            return None
        try:
            values = configuration(conflict["effective_config"], effective=True)
        except ValueError:
            return None
        if set(values) != {"heartbeat_interval"}:
            return None
        with configuration_journal(config) as state:
            if any(state[key] != snapshot[key] for key in ("remote_version", "local_revision", "effective", "ack")):
                return None
            updated = configured(config, values)
            install(updated)
            state["remote_version"] = version
            state["effective"] = state["last_valid"] = values
        return updated

    def configure(self, config, install, *, capturing=False):
        """Durable config receipts reuse the bounded request transport.

        Disk/application work stays out of the independent WSS reader. The
        runtime invokes this before consuming another capture start command.
        """
        with self._lock:
            ctx = self._active
            if ctx is None or not ctx.usable or CONFIG_CAPABILITY not in ctx.ready["capabilities"]:
                self.configuration_pending = False
                return config
            incoming, ctx.configuration = ctx.configuration, None
        self.configuration_pending = True
        if incoming:
            stage_configuration(config, incoming)
        with configuration_journal(config) as state:
            if state["phase"] == "rollback":
                if capturing:
                    return config
                config = configured(config, state["last_valid"])
                install(config)
                state["effective"], state["phase"] = state["last_valid"], "stable"
            snapshot = dict(state)
        ack = snapshot["ack"]
        report = (ctx, snapshot["local_revision"], snapshot["effective"])
        conflict = None
        if not self._matches_configuration_report(ctx, snapshot) and (not ack or ack["local_revision"] != snapshot["local_revision"]):
            try:
                receipt = self._request("config_local", {"base_version": snapshot["remote_version"],
                    "local_revision": snapshot["local_revision"], "effective_config": snapshot["effective"]}, "config_receipt")
            except ControlRejected as exc:
                if str(exc) != "CONFIG_VERSION_CONFLICT" or not exc.correlated:
                    raise
                reconciled = self._reconcile_configuration(config, snapshot, exc.configuration, install,
                    capturing=capturing or bool(ack))
                if reconciled is None:
                    conflict = exc
                else:
                    config = reconciled
                    self._configuration_reported = (ctx, snapshot["local_revision"], configuration_values(config))
            else:
                if (type(receipt.get("local_revision")) is not int
                        or receipt["local_revision"] != snapshot["local_revision"]
                        or type(receipt.get("version")) is not int
                        or not 0 <= receipt["version"] <= 9223372036854775806):
                    raise ControlRejected("INVALID_RECEIPT", correlated=True)
                with configuration_journal(config) as state:
                    state["remote_version"] = max(state["remote_version"], receipt["version"])
                self._configuration_reported = report
        with configuration_journal(config) as state:
            candidate = state["candidate"]
        if candidate and not ack:
            received = self._configuration_received
            if received is None or received[0] is not ctx or received[1] != candidate["config_id"]:
                receipt = self._request("config_received", {"config_id": candidate["config_id"]}, "config_receipt")
                if receipt.get("config_id") != candidate["config_id"]:
                    raise ControlRejected("INVALID_RECEIPT", correlated=True)
                self._configuration_received = (ctx, candidate["config_id"])
            config = apply_configuration(config, install, capturing=capturing)
        with configuration_journal(config) as state:
            ack = state["ack"]
        if ack:
            receipt = self._request("config_ack", ack, "config_receipt")
            if receipt.get("config_id") != ack["config_id"] or receipt.get("state") not in {"aplicado", "fallido"}:
                raise ControlRejected("INVALID_RECEIPT", correlated=True)
            with configuration_journal(config) as state:
                if receipt["state"] == "fallido" and ack["success"] and state["local_revision"] == ack["local_revision"]:
                    state["phase"] = "rollback"
                    if not capturing:
                        config = configured(config, state["last_valid"])
                        install(config)
                        state["effective"], state["phase"] = state["last_valid"], "stable"
                elif receipt["state"] == "aplicado" and ack["success"] and state["local_revision"] == ack["local_revision"]:
                    state["last_valid"] = state["effective"]
                    self._configuration_reported = (ctx, state["local_revision"], state["effective"])
                    conflict = None
                state["ack"] = None
        with configuration_journal(config) as state:
            self.configuration_pending = bool(state["candidate"] or state["ack"] or state["phase"] != "stable"
                or not self._matches_configuration_report(ctx, state))
        if conflict:
            raise conflict
        return config

    def authorize_start(self, command):
        # Una orden encolada puede pertenecer a un lease reemplazado o haber
        # sido cancelada antes de que el runtime la consumiera.
        snapshot = self.sync()
        with self._lock:
            ctx = self._active
            if ctx is None or self.configuration_pending or ctx.configuration:
                return False
        return any(item["command_id"] == str(command.command_id)
                   and item["session_id"] == str(command.session_id)
                   and item["kind"] == "inicio" for item in snapshot["commands"])

    def commands(self, box):
        self._check_box(box)
        with self._lock:
            ctx = self._active
            if ctx is None or not ctx.usable or ctx.error is not None:
                self._raise_connection_error(ctx.error if ctx is not None else None)
            orders = sorted((ctx.commands | self._stops).values(),
                            key=lambda c: (c.kind != "detencion", c.scheduled_start))
            ctx.commands.clear()
            self._stops.clear()
        return tuple(orders)

    def acknowledge(self, box, command_id, *, success=True, last_sequence=None, error_code="", occurred_at=None):
        with self._ack_lock:
            return self._acknowledge(box, command_id, success=success, last_sequence=last_sequence,
                                     error_code=error_code, occurred_at=occurred_at)

    def _acknowledge(self, box, command_id, *, success, last_sequence, error_code, occurred_at):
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
        if (self._intervention_path(path).exists()
                or (self._outbox / "quarantine" / path.name).exists()):
            raise AckRejected("ACK_INTERVENTION")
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
                    # Persistir el resultado nuevo antes de esperar a la red.
                    # El servidor admite el éxito aunque no haya recibido el fallo.
                    persist = True
                else:
                    data = saved
        if persist:
            atomic_write_json(path, data)
        return self._deliver_ack(path, data, record)

    def _intervention_path(self, path):
        return self._outbox / "intervention" / path.name

    def _deliver_ack(self, path, data, record):
        if time.monotonic() < self._ack_retry_at.get(path.name, 0):
            raise AckRejected("ACK_RETRY_PENDING", recoverable=True, correlated=True)
        try:
            result = self._request("command_ack", data, "command_receipt")
        except ControlRejected as exc:
            if not exc.correlated or str(exc) in {"CONNECTION_REPLACED", "CONTROL_CREDENTIAL_INVALID"}:
                raise
            # Un cierre histórico puede quedar validado al reconciliarse por HTTPS.
            retry = exc.recoverable or (record["kind"] == "detencion" and str(exc) == "INVALID_TIMESTAMP")
            if retry:
                self._ack_retry_at[path.name] = time.monotonic() + 10
            else:
                target = self._intervention_path(path)
                private_directory(target.parent)
                durable_replace(path, target)
                atomic_write_json(target.with_suffix(".reason"), {"code": str(exc)})
            raise AckRejected(str(exc), recoverable=retry, correlated=True) from None
        if (result.get("command_id") != data["command_id"]
                or result.get("session", {}).get("session_id") != data["session_id"]):
            raise ControlUnavailable("INVALID_RECEIPT")
        self._confirm_local(data)
        durable_unlink(path)
        self._ack_retry_at.pop(path.name, None)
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

    def _read_ack(self, path, command_stem=None):
        from .recovery import read_json
        data = read_json(path)
        required = {"command_id", "session_id", "success", "occurred_at"}
        if (not isinstance(data, dict) or not required <= data.keys()
                or data.keys() - required - {"last_sequence", "error_code"}
                or type(data["success"]) is not bool
                or str(identifier(data["command_id"])) != (command_stem or path.stem)):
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

    def replay_acknowledgements(self, *, limit=8, periodic=False):
        with self._ack_lock:
            now = time.monotonic()
            if periodic and now - self._last_replay < 10:
                return
            self._last_replay = now
            return self._replay_acknowledgements(limit)

    def _replay_acknowledgements(self, limit):
        from .command_journal import CommandJournal
        journal = CommandJournal(state_root(self.config), self.config.box_id)
        for part in sorted(self._outbox.glob("*.part")):
            destination = part.with_name(part.name[:-5] if part.name.endswith(".json.part")
                                          else part.stem + ".json")
            try:
                data = self._read_ack(part, destination.stem)
                record = journal.get(data["command_id"])
                self._validate_ack_record(data, record)
                if destination.exists():
                    try:
                        previous = self._read_ack(destination)
                        self._validate_ack_record(previous, record)
                    except (ValueError, KeyError, TypeError, RuntimeError):
                        self._quarantine_ack(destination)
                    else:
                        if previous == data:
                            durable_unlink(part)
                            continue
                        if previous["success"] or not data["success"]:
                            raise ValueError("AGENT_ACK_CONFLICT")
                durable_replace(part, destination)
            except (ValueError, KeyError, TypeError, RuntimeError):
                self._quarantine_ack(part)

        # El journal es la evidencia original aunque el proceso haya caído
        # antes de escribir el outbox. No volver a derivar la hora o secuencia.
        for record in journal._records():
            if record["state"] != "executed":
                continue
            path = self._outbox / (record["command_id"] + ".json")
            if (self._intervention_path(path).exists()
                    or (self._outbox / "quarantine" / path.name).exists()):
                continue
            data = dict(command_id=record["command_id"], session_id=record["session_id"],
                        occurred_at=record["occurred_at"], success=not record.get("error_code"))
            if record.get("error_code"):
                data["error_code"] = record["error_code"]
            if record["last_sequence"] is not None:
                data["last_sequence"] = record["last_sequence"]
            if path.exists():
                try:
                    previous = self._read_ack(path)
                    self._validate_ack_record(previous, record)
                except (ValueError, KeyError, TypeError, RuntimeError):
                    self._quarantine_ack(path)
                    continue
                else:
                    if previous["success"] or not data["success"]:
                        continue
            atomic_write_json(path, data)
        attempts = 0
        for path in sorted(self._outbox.glob("*.json")):
            if time.monotonic() < self._ack_retry_at.get(path.name, 0):
                continue
            try:
                data = self._read_ack(path)
                record = journal.get(data["command_id"])
                self._validate_ack_record(data, record)
            except (ValueError, KeyError, TypeError, RuntimeError):
                self._quarantine_ack(path)
                continue
            attempts += 1
            try:
                self._deliver_ack(path, data, record)
            except AckRejected:
                pass
            if attempts >= limit:
                break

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
        with self._lock:
            ctx, self._active = self._active, None
            self.ready = None
        if ctx is not None:
            self._invalidate(ctx, ConnectionError("CONTROL_DISCONNECTED"))
