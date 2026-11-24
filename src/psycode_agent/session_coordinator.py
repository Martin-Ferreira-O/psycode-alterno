
"""Ejecucion local de ordenes SCRUM-71 dentro del agente SCRUM-72."""

from dataclasses import replace
import threading
import time
from datetime import datetime, timedelta, timezone

from .control import AckRejected

from psycode_agent.domain import Command

from .audio_chunker import MicrophoneCaptureError
from .capture_observations import record_fault
from .capture_runner import CaptureRunner
from .session_state import SessionState
from .fragment_store import FragmentStore, FragmentStoreError
from .config import state_root
from .microphone import wait_until_idle


class StopCaptureError(RuntimeError):
    """Una detención fallida puede reintentarse con la misma orden."""


class StaleCommand(RuntimeError):
    """La orden ya no puede abrir el micrófono."""


class SessionCoordinator:
    """Ejecuta órdenes de captura y conserva sus confirmaciones."""

    def __init__(
        self,
        config,
        control,
        runner_factory=CaptureRunner,
        stop_timeout=60,
        journal=None,
    ):
        self.config = config
        self.control = control
        self.runner_factory = runner_factory
        self.stop_timeout = stop_timeout
        self.journal = journal
        self.state_root = journal.root.parent if journal is not None else state_root(config)
        self.local_state = SessionState(config, root=self.state_root) if journal is not None else None
        self._pending_stop_confirmations = {}
        self._pending_start_failures = {}

        self.session_id = None
        self.runner = None
        self.thread = None
        self.capture_error = None
        self.capture_fault = None
        self.capture_fault_detail = None
        self._interruption_reported = False

        self._start_command_id = None
        self._stop_confirmation = None
        self._stop_command_id = None
        self._stop_failed_at = None
        self._completed_commands = {}
        self._pending_start = None
        self._pending_confirmation = None
        self._deadline = None
        self._deadline_timer = None
        self._early_thread = None
        self._starting_runner = None
        self._starting_session = None
        self._latest_capture_session = None
        self._capture_state_lock = threading.RLock()
        self._stopped_sessions = set()
        self.start_allowed = lambda: True
        self._unknown_stops = {}

    @property
    def has_control_intervention(self):
        folder = self.state_root / self.config.box_id / "ack-outbox" / "intervention"
        return bool(self._unknown_stops) or next(folder.glob("*.json"), None) is not None

    @property
    def capture_in_progress(self):
        with self._capture_state_lock:
            return self._starting_session is not None or self.session_id is not None

    def capture_observation(self):
        with self._capture_state_lock:
            runner = self.runner or self._starting_runner
            session = self._latest_capture_session
            return {
                "capturing": runner is not None,
                "capture": runner.diagnostics() if runner is not None else None,
                "capture_fault": self.capture_fault,
                "latest_session_id": str(session) if session is not None else None,
            }

    def _record_capture_fault(self, session_id, code, *, fault_detail=None):
        with self._capture_state_lock:
            self.capture_fault = code
            self.capture_fault_detail = fault_detail
        try:
            record_fault(self.state_root, self.config.box_id, session_id, code, fault_detail=fault_detail)
        except OSError:
            pass

    def _local_end(self, session_id, runner=None, *, reason_code="RECOVERY_STOPPED"):
        existing = self.local_state.get(session_id) if self.local_state is not None else None
        if existing is not None and existing["final_sequence"] is not None:
            return existing
        if self.local_state is None and (runner is None or not hasattr(runner, "store")):
            return {"capture_ended_at": self._now().isoformat(), "final_sequence": None}
        store = runner.store if runner is not None else FragmentStore(self.journal.root.parent / "fragments")
        recovered = True
        if hasattr(store, "recover_session"):
            try:
                report = store.recover_session(session_id)
                if isinstance(report, dict) and report.get("busy", 0):
                    recovered = False
            except (FragmentStoreError, OSError):
                recovered = False
        try:
            final_sequence = store.last_sequence(session_id) if recovered else None
        except FragmentStoreError:
            # La evidencia de cierre físico existe aunque el final requiera revisión.
            final_sequence = None
        if existing:
            ended_at = datetime.fromisoformat(existing["capture_ended_at"])
        elif (runner is not None and type(getattr(runner, "capture_started_tick", None)) in (int, float)
              and getattr(self.config, "autonomous", False)):
            ended_at = runner.capture_started_at + timedelta(
                seconds=max(0, time.monotonic() - runner.capture_started_tick))
        else:
            ended_at = self._now()
        if self.local_state is not None:
            return self.local_state.record(session_id, ended_at, final_sequence, reason_code,
                                           fault_code=self.capture_fault if runner is not None else None,
                                           fault_detail=self.capture_fault_detail if runner is not None else None)
        return {"capture_ended_at": ended_at.isoformat(), "final_sequence": final_sequence}

    def _release_capture(self, session_id):
        with self._capture_state_lock:
            if self.session_id != session_id and self._starting_session != session_id:
                return
            if self._deadline_timer is not None:
                self._deadline_timer.cancel()
            self.session_id = None
            self.runner = None
            self.thread = None
            self._start_command_id = None
            self._starting_runner = None
            self._starting_session = None
            self._early_thread = None
            self._stop_confirmation = None
            self._stop_command_id = None
            self._stop_failed_at = None

    def _finalize_local_capture(self, session_id, runner):
        try:
            return self._local_end(session_id, runner,
                reason_code=getattr(runner, "local_end_reason", "AGENT_INTERRUPTED"))
        finally:
            self._release_capture(session_id)

    def reconcile_startup(self, unresolved):
        """Esperar el cierre del proceso de audio previo y recuperar sus WAV."""
        wait_until_idle(self.state_root)
        if self.journal is not None:
            self._pending_start_failures.update(
                (command.command_id, (command, saved))
                for command, saved in self.journal.pending_start_failures()
            )
        for sid in sorted({item["session_id"] for item in unresolved}):
            self._local_end(sid, reason_code="RECOVERY_STOPPED")
        return unresolved

    def request_stop(self, command):
        """El lector WSS puede cortar durante la espera del ACK de inicio."""
        with self._capture_state_lock:
            self._stopped_sessions.add(command.session_id)
            if self.session_id == command.session_id:
                runner = self.runner
            elif self._starting_session == command.session_id:
                runner = self._starting_runner
            else:
                return
            if runner is not None:
                runner.authorized_end = min(runner.authorized_end or command.scheduled_end, command.scheduled_end)
                runner.local_end_reason = "AGENT_STOPPED"
                runner.stop()

    @staticmethod
    def _now():
        return datetime.now(timezone.utc)


    def inspect_recovery(self, command: Command):
        """Inspecciona una orden persistida después de comprobar el cierre local."""

        if not isinstance(command, Command):
            raise TypeError("Se esperaba un Command de SCRUM-71")

        if command.box != self.config.box_id:
            raise ValueError("La orden pertenece a otro box")

        if self.journal is None:
            raise RuntimeError("No existe un registro persistente configurado")

        if self.session_id is not None:
            raise RuntimeError("No se puede recuperar con una sesion activa")

        saved = self.journal.get(command.command_id)

        if saved is None:
            return None

        if (
            saved["session_id"] != str(command.session_id)
            or saved["box"] != command.box
            or saved["kind"] != command.kind
        ):
            raise ValueError("Los datos de la orden no coinciden")

        if saved["state"] not in ("prepared", "executed", "acknowledged"):
            raise ValueError("Estado persistido desconocido")

        wait_until_idle(self.state_root)

        return {
            "command_id": command.command_id,
            "session_id": command.session_id,
            "kind": command.kind,
            "journal_state": saved["state"],
            "occurred_at": saved["occurred_at"],
            "last_sequence": saved["last_sequence"],
            "requires_reconciliation": True,
        }


    def handle_command(self, command: Command):
        """Ejecuta una orden previamente recibida del backend."""

        if not isinstance(command, Command):
            raise TypeError("Se esperaba un Command de SCRUM-71")

        if command.box != self.config.box_id:
            raise ValueError("La orden pertenece a otro box")

        if command.command_id in self._completed_commands:
            return self._completed_commands[command.command_id]

        if command.kind == "inicio":
            if (
                self.session_id is None
                and self._pending_start is None
                and self.journal is not None
                and self.journal.get(command.command_id) is not None
            ):
                saved = self.journal.get(command.command_id)
                if saved.get("error_code") == "AGENT_START_FAILED":
                    return self._confirm_start_failure(command, saved)
                return self.recover_start_interruption(command)

            return self._start(command)

        if command.kind == "detencion":
            if self.session_id is None and self.journal is not None:
                saved = self.journal.get(command.command_id)

                if saved is not None and saved["state"] in (
                    "executed",
                    "acknowledged",
                ):
                    return self.recover_stop_confirmation(command)

            with self._capture_state_lock:
                if self.session_id == command.session_id or self._starting_session == command.session_id:
                    runner = self.runner or self._starting_runner
                    thread = self.thread or self._early_thread
                else:
                    runner = thread = None
            if runner is None:
                return self._stop_orphan(command)
            return self._stop(command, runner, thread)


        raise ValueError("Tipo de orden desconocido")

    def retry_pending_confirmation(self):
        """Reintenta el ACK aunque el backend ya no reentregue la orden."""
        for command, saved in tuple(self._pending_start_failures.values()):
            try:
                self._confirm_start_failure(command, saved)
            except AckRejected as exc:
                if not exc.recoverable:
                    self._pending_start_failures.pop(command.command_id, None)
        for command, local in tuple(self._pending_stop_confirmations.values()):
            try:
                self._send_stop_confirmation(command, local)
            except AckRejected as exc:
                if not exc.recoverable:
                    self._pending_stop_confirmations.pop(command.command_id, None)
        for cid, (command, retry_at) in tuple(self._unknown_stops.items()):
            if time.monotonic() >= retry_at:
                self._unknown_stops.pop(cid, None)
                try:
                    self._stop_orphan(command)
                except AckRejected:
                    pass
        if self._pending_confirmation is not None:
            try:
                self.handle_command(self._pending_confirmation)
            except (AckRejected, StaleCommand):
                pass

    def _confirm_start_failure(self, command, saved):
        if self.journal is not None:
            saved = self.journal.get(command.command_id)
        if saved["state"] != "acknowledged":
            self.control.acknowledge(self.config.box_id, command.command_id, success=False,
                error_code=saved["error_code"], occurred_at=datetime.fromisoformat(saved["occurred_at"]))
            if self.journal is not None:
                self.journal.mark_acknowledged(command)
        self._pending_start_failures.pop(command.command_id, None)
        self._completed_commands[command.command_id] = None

    def reject_start(self, command):
        tick = time.monotonic()
        command_clock = getattr(type(self.control), "command_clock", None)
        reference = getattr(self.control, "clock_reference", None)
        occurred_at = (command_clock(self.control, command, tick)[0]
                       if command_clock and reference is not None else self._now())
        if self.journal is not None:
            saved = self.journal.prepare(command)
            if saved["state"] == "prepared":
                saved = self.journal.mark_executed(command, occurred_at, error_code="AGENT_START_FAILED")
            elif not saved.get("error_code"):
                return self.handle_command(command)
        else:
            saved = {"state": "executed", "occurred_at": occurred_at.isoformat(),
                     "error_code": "AGENT_START_FAILED"}
        self._pending_start_failures[command.command_id] = (command, saved)
        return self._confirm_start_failure(command, saved)

    def _start(self, command):
        """Abre el micrófono una vez y confirma al recibir las primeras muestras."""

        if self._pending_start is None and (
                command.session_id in self._stopped_sessions
                or (self.journal is not None and self.journal.stop_requested(command.session_id))):
            raise StaleCommand("AGENT_SESSION_STOPPED")

        if self.session_id is not None or (
                self._starting_session is not None and self._starting_session != command.session_id):
            raise StaleCommand("Ya existe una sesion en el agente")

        if self._pending_start is not None:
            pending_id, pending_session, started_at, runner = (
                self._pending_start
            )

            if (
                pending_id != command.command_id
                or pending_session != command.session_id
            ):
                raise StaleCommand(
                    "Existe otra orden de inicio pendiente de confirmacion"
                )

        else:
            authorize = getattr(type(self.control), "authorize_start", None)
            if (authorize is not None and self.control.connection is not None
                    and not authorize(self.control, command)):
                raise StaleCommand("AGENT_COMMAND_REVOKED")
            accepted_tick = time.monotonic()
            command_clock = getattr(type(self.control), "command_clock", None)
            if command_clock is not None and (self.control.connection is not None
                    or getattr(self.control, "stop_event", None) is not None):
                now, latest = command_clock(self.control, command, accepted_tick)
            else:
                now = latest = self._now()
            latest = max(now, latest)
            if not self.start_allowed() or not command.scheduled_start <= now <= latest < command.scheduled_end:
                raise StaleCommand("Inicio fuera de la ventana autorizada")

            if command.audio_chunk_overlap is not None and (
                    command.audio_chunk_duration is None or type(command.audio_chunk_overlap) is not int
                    or command.audio_chunk_overlap != 0):
                raise ValueError("INVALID_CHUNK_OVERLAP")
            capture_config = self.config
            if command.audio_chunk_duration is not None:
                import math
                duration = command.audio_chunk_duration
                limit = max(10, math.ceil((command.scheduled_end - command.scheduled_start).total_seconds()))
                if type(duration) is not int or not 10 <= duration <= limit:
                    raise ValueError("INVALID_CHUNK_DURATION")
                capture_config = replace(self.config, chunk_duration=duration,
                                         chunk_overlap=1 if command.audio_chunk_overlap is None else command.audio_chunk_overlap)
                if not 0 <= capture_config.chunk_overlap < duration:
                    raise ValueError("INVALID_CHUNK_OVERLAP")

            if self.journal is not None:
                self.journal.prepare(command)

            self.capture_error = None
            runner = self.runner_factory(capture_config)
            runner.capture_command_id = command.command_id
            runner.capture_started_at = now
            runner.capture_started_tick = accepted_tick
            self._deadline = accepted_tick + (command.scheduled_end - latest).total_seconds()
            runner.capture_deadline = self._deadline
            runner.capture_clock = (accepted_tick, now, latest)
            runner.authorized_end = command.scheduled_end
            with self._capture_state_lock:
                stopped = command.session_id in self._stopped_sessions or not self.start_allowed()
                if not stopped:
                    self.capture_fault = None
                    self.capture_fault_detail = None
                    self._starting_runner, self._starting_session = runner, command.session_id
                    self._latest_capture_session = command.session_id
            if stopped:
                raise StaleCommand("AGENT_SESSION_STOPPED")

            if getattr(self.config, "autonomous", False):
                def expire():
                    with self._capture_state_lock:
                        if not runner.stop_event.is_set():
                            runner.local_end_reason = "AUTHORIZATION_ENDED"
                            runner.stop()

                self._deadline_timer = threading.Timer(max(0, self._deadline - time.monotonic()), expire)
                self._deadline_timer.daemon = True
                self._deadline_timer.start()

                def early_capture():
                    try:
                        with self._capture_state_lock:
                            if (not self.start_allowed() or command.session_id in self._stopped_sessions):
                                runner.stop()
                                return
                        runner.run(command.session_id, runner.capture_started_at)
                    except Exception as exc:
                        with self._capture_state_lock:
                            self.capture_error = exc
                            if isinstance(exc, MicrophoneCaptureError):
                                code = str(exc)
                                fault_detail = exc.detail
                                # El servidor puede emitir una orden nueva después de confirmar
                                # el cierre. El WAV de esta sesión conserva su línea de tiempo.
                                if not getattr(runner, "local_end_reason", None):
                                    runner.local_end_reason = "RECOVERY_STOPPED"
                            else:
                                code = "DISK_LOW" if str(exc) == "DISK_LOW" else "LOCAL_CAPTURE_FAILED"
                                fault_detail = None
                                if not getattr(runner, "local_end_reason", None):
                                    runner.local_end_reason = "DISK_LOW" if code == "DISK_LOW" else "AGENT_INTERRUPTED"
                        self._record_capture_fault(command.session_id, code, fault_detail=fault_detail)
                    finally:
                        try:
                            if runner.audio_ready.is_set():
                                if self.capture_error is not None:
                                    wait_until_idle(self.state_root)
                                self._finalize_local_capture(command.session_id, runner)
                            else:
                                self._release_capture(command.session_id)
                        except Exception as exc:
                            self.capture_error = exc
                            if self.capture_fault is None:
                                self._record_capture_fault(command.session_id, "LOCAL_CAPTURE_FAILED")

                self._early_thread = threading.Thread(target=early_capture, name="capture-audio", daemon=True)
                self._early_thread.start()
                ready_limit = min(time.monotonic() + 15, self._deadline)
                while not runner.audio_ready.is_set() and not runner.capture_finished.is_set():
                    remaining = ready_limit - time.monotonic()
                    if remaining <= 0 or runner.stop_event.is_set():
                        break
                    runner.audio_ready.wait(min(0.05, remaining))
                if not runner.audio_ready.is_set():
                    timed_out = (not runner.stop_event.is_set() and not runner.capture_finished.is_set()
                                 and ready_limit < runner.capture_deadline and time.monotonic() >= ready_limit)
                    runner.stop()
                    if timed_out:
                        self._record_capture_fault(command.session_id, "MICROPHONE_NO_AUDIO")
                    return self.reject_start(command)
                started_at = runner.first_audio_at
            else:
                started_at = runner.capture_started_at

            # Un reintento envía el mismo instante y no reabre el micrófono.
            self._pending_start = (
                command.command_id,
                command.session_id,
                started_at,
                runner,
            )

        # Registrar la ejecucion antes de confirmar al backend.
        if self.journal is not None:
            self.journal.mark_executed(
                command,
                occurred_at=started_at,
            )

        # Confirmar el inicio con SCRUM-71.
        self._pending_confirmation = command
        try:
            self.control.acknowledge(self.config.box_id, command.command_id,
                                     success=True, occurred_at=started_at)
        except AckRejected as exc:
            if not exc.recoverable:
                runner.local_end_reason = "AGENT_INTERRUPTED"
                runner.stop()
                if getattr(self.config, "autonomous", False) and self.capture_fault is None:
                    self._record_capture_fault(command.session_id, "START_ACK_REJECTED")
                self._pending_start = None
                self._pending_confirmation = None
                self._completed_commands[command.command_id] = None
            raise

        # Guardar la confirmacion en el registro persistente.
        if self.journal is not None:
            self.journal.mark_acknowledged(command)

        with self._capture_state_lock:
            if getattr(self.config, "autonomous", False):
                if not self.start_allowed():
                    runner.stop()
                if (runner.stop_event.is_set() or runner.capture_finished.is_set()
                        or self.capture_error is not None or time.monotonic() >= self._deadline):
                    # Confirmar tarde habilita recuperar pendientes, nunca reinicia audio.
                    self._pending_start = None
                    self._pending_confirmation = None
                    self._completed_commands[command.command_id] = command.session_id
                    return command.session_id
                runner.authorization_confirmed.set()
            self._pending_start = None
            self.session_id = command.session_id
            self._start_command_id = command.command_id
            self.runner = runner
            self._interruption_reported = False
            if getattr(self.config, "autonomous", False):
                self.thread = self._early_thread

        def capture_task():
            try:
                runner.run(
                    session_id=command.session_id,
                    captured_at_start=started_at,
                )

            except Exception as exc:
                self.capture_error = exc

                # Comunicar solamente un codigo tecnico.
                try:
                    self.control.interrupted(
                        self.config.box_id,
                        command.session_id,
                        error_code="AGENT_INTERRUPTED",
                    )

                except Exception:
                    self._interruption_reported = False

                else:
                    self._interruption_reported = True

        if getattr(self.config, "autonomous", False):
            runner.worker.notify_new_fragment()
        else:
            self.thread = threading.Thread(target=capture_task, name=f"capture-{self.config.box_id}")
            self.thread.start()

        self._completed_commands[command.command_id] = (
            command.session_id
        )
        self._pending_confirmation = None

        return command.session_id

    def _send_stop_confirmation(self, command, local):
        last = local["final_sequence"]
        if last is None:
            return None
        ended_at = datetime.fromisoformat(local["capture_ended_at"])
        self.control.acknowledge(self.config.box_id, command.command_id,
            success=True, last_sequence=last, occurred_at=ended_at)
        if self.journal is not None:
            self.journal.mark_acknowledged(command)
        self._pending_stop_confirmations.pop(command.command_id, None)
        self._completed_commands[command.command_id] = last
        return last

    def _stop(self, command, runner, thread):
        """Cerrar el micrófono y el último WAV antes de confirmar la secuencia."""
        if self.journal is not None:
            self.journal.prepare(command)
        self._stop_command_id = command.command_id
        try:
            runner.local_end_reason = "AGENT_STOPPED"
            runner.stop()
            if thread is not None:
                thread.join(timeout=self.stop_timeout)
                if thread.is_alive():
                    raise RuntimeError("AGENT_CAPTURE_STOP_TIMEOUT")
            local = self._local_end(command.session_id, runner, reason_code="AGENT_STOPPED")
        except Exception as exc:
            if self._stop_failed_at is None:
                self._stop_failed_at = self._now()
            self.control.acknowledge(self.config.box_id, command.command_id,
                success=False, error_code="AGENT_STOP_FAILED", occurred_at=self._stop_failed_at)
            raise StopCaptureError("AGENT_STOP_FAILED") from exc
        self._stopped_sessions.add(command.session_id)
        self._release_capture(command.session_id)
        last = local["final_sequence"]
        if last is None:
            self._unknown_stops[command.command_id] = (command, time.monotonic() + 2)
            return None
        if self.journal is not None:
            self.journal.mark_executed(command,
                datetime.fromisoformat(local["capture_ended_at"]), last)
        self._pending_stop_confirmations[command.command_id] = (command, local)
        return self._send_stop_confirmation(command, local)

    def _stop_orphan(self, command):
        if self.journal is None:
            raise RuntimeError("AGENT_RECOVERY_REQUIRED")
        self.journal.prepare(command)
        if not self.journal.has_start(command.session_id):
            # Una raíz nueva no puede afirmar que la instalación anterior generó cero WAV.
            self._unknown_stops.setdefault(command.command_id, (command, time.monotonic() + 10))
            return None
        local = self.local_state.get(command.session_id)
        if local is None or local["final_sequence"] is None:
            if self.capture_in_progress:
                self._unknown_stops.setdefault(command.command_id, (command, time.monotonic() + 2))
                return None
            wait_until_idle(self.state_root)
            local = self._local_end(command.session_id)
        if local["final_sequence"] is None:
            self._unknown_stops[command.command_id] = (command, time.monotonic() + 2)
            return None
        self._unknown_stops.pop(command.command_id, None)
        self.journal.mark_executed(command,
            datetime.fromisoformat(local["capture_ended_at"]), local["final_sequence"])
        self._pending_stop_confirmations[command.command_id] = (command, local)
        return self._send_stop_confirmation(command, local)

    def recover_start_interruption(self, command: Command):
        """Detecta inicios persistidos sin captura activa en el proceso."""

        if not isinstance(command, Command):
            raise TypeError("Se esperaba un Command de SCRUM-71")

        if command.box != self.config.box_id:
            raise ValueError("La orden pertenece a otro box")

        if command.kind != "inicio":
            raise ValueError("Solo se recuperan inicios")

        if self.journal is None:
            raise RuntimeError("No existe un registro persistente")

        if self.session_id is not None or self._pending_start is not None:
            raise RuntimeError("Existe una captura activa o pendiente")

        saved = self.journal.get(command.command_id)

        if saved is None:
            raise RuntimeError("La orden no existe en el registro")

        if (
            saved["session_id"] != str(command.session_id)
            or saved["box"] != command.box
            or saved["kind"] != command.kind
        ):
            raise ValueError("Los datos de la orden no coinciden")

        wait_until_idle(self.state_root)
        self._local_end(command.session_id, reason_code="RECOVERY_STOPPED")
        if saved["state"] == "prepared":
            # No hay primera muestra durable: cerrar sin volver a abrir.
            return self.reject_start(command)
        if saved["state"] == "executed":
            self.control.acknowledge(self.config.box_id, command.command_id,
                occurred_at=datetime.fromisoformat(saved["occurred_at"]))
            self.journal.mark_acknowledged(command)
        self._completed_commands[command.command_id] = command.session_id
        return command.session_id

    def recover_stop_confirmation(self, command: Command):
        """Recupera la confirmacion de una detencion ya ejecutada."""

        if not isinstance(command, Command):
            raise TypeError("Se esperaba un Command de SCRUM-71")

        if command.box != self.config.box_id:
            raise ValueError("La orden pertenece a otro box")

        if command.kind != "detencion":
            raise ValueError("Solo se recuperan detenciones")

        if self.journal is None:
            raise RuntimeError("No existe un registro persistente")

        saved = self.journal.get(command.command_id)

        if saved is None:
            raise RuntimeError("La orden no existe en el registro")

        if (
            saved["session_id"] != str(command.session_id)
            or saved["box"] != command.box
            or saved["kind"] != command.kind
        ):
            raise ValueError("Los datos de la orden no coinciden")

        # Verificar el estado antes de validar la secuencia.
        if saved["state"] not in ("executed", "acknowledged"):
            raise RuntimeError("La detencion requiere reconciliacion")

        last_sequence = saved["last_sequence"]

        if (
            not isinstance(last_sequence, int)
            or isinstance(last_sequence, bool)
            or last_sequence < -1
        ):
            raise ValueError("Ultima secuencia persistida invalida")

        if saved["state"] == "acknowledged":
            self._completed_commands[command.command_id] = last_sequence
            return last_sequence


        local = self.local_state.get(command.session_id) if self.local_state is not None else None
        if local is None:
            # Journals anteriores siguen requiriendo comprobar el cierre físico.
            wait_until_idle(self.state_root)

        occurred_at = datetime.fromisoformat(saved["occurred_at"])

        if occurred_at.tzinfo is None:
            raise ValueError("La fecha persistida requiere zona horaria")

        # Reutilizar los datos originales de la detencion.
        self.control.acknowledge(
            self.config.box_id,
            command.command_id,
            success=True,
            last_sequence=last_sequence,
            occurred_at=occurred_at,
        )

        self.journal.mark_acknowledged(command)

        self._completed_commands[command.command_id] = last_sequence

        return last_sequence


    def shutdown_after_control_failure(self):
        """Cierre del proceso; las caídas transitorias no llaman este método."""
        with self._capture_state_lock:
            closing_session = self.session_id or self._starting_session
            runner = self.runner or self._starting_runner
            thread = self.thread or self._early_thread
            if runner is None:
                return
            if not getattr(runner, "local_end_reason", None):
                runner.local_end_reason = "SHUTDOWN"
            runner.stop()
        if thread is not None:
            thread.join(timeout=self.stop_timeout)
            if thread.is_alive():
                raise RuntimeError("AGENT_CAPTURE_STOP_TIMEOUT")
        self._local_end(closing_session, runner, reason_code="SHUTDOWN")
        self._release_capture(closing_session)

    def heartbeat(self):
        """Informa actividad mediante el adaptador de SCRUM-71."""

        with self._capture_state_lock:
            session_id = self.session_id
            error = self.capture_error
        if session_id is None:
            return None
        if error is not None:
            if getattr(self.config, "autonomous", False):
                # El cierre durable informa el motivo después de liberar el
                # micrófono. La interrupción WSS forzaría un fallo antes del cierre.
                return None
            if not self._interruption_reported:
                self.control.interrupted(self.config.box_id, session_id, error_code="AGENT_INTERRUPTED")
                self._interruption_reported = True
            raise RuntimeError("La captura termino con un fallo tecnico") from error
        return self.control.heartbeat(self.config.box_id, session_id)
