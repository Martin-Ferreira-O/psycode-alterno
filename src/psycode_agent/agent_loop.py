"""Ciclo de consulta de ordenes y heartbeat del agente SCRUM-72."""

import threading
import time

import httpx

from .session_coordinator import SessionCoordinator, StaleCommand, StopCaptureError
from .control import AckRejected
from .command_journal import CommandJournal


class AgentLoop:
    def __init__(
        self,
        config,
        control,
        coordinator=None,
        clock=None,
    ):
        self.config = config
        self.control = control
        if coordinator is None:
            state_root = getattr(config, "agent_state_root", "")

            if not state_root:
                raise ValueError(
                    "AGENT_STATE_ROOT no esta configurado"
                )

            journal = CommandJournal(
                root=state_root,
                box_id=config.box_id,
            )

            coordinator = SessionCoordinator(
                config=config,
                control=control,
                journal=journal,
            )

        self.coordinator = coordinator


        self.clock = clock or time.monotonic

        self.poll_interval = config.control_tick_interval
        self.heartbeat_interval = config.heartbeat_interval
        self.max_control_failures = getattr(
            config,
            "control_max_failures",
            6,
        )

        if self.poll_interval <= 0:
            raise ValueError("Intervalo de consulta invalido")

        if self.heartbeat_interval <= 0:
            raise ValueError("Intervalo de heartbeat invalido")

        if self.max_control_failures < 1:
            raise ValueError("Maximo de fallos invalido")

        self._last_heartbeat_at = None
        self._heartbeat_session_id = None
        self.capture_allowed = True
        self.configuration_ready = True


    def check_startup_recovery(self):
        """Verifica el journal y recupera el audio antes de arrancar."""

        journal = getattr(self.coordinator, "journal", None)

        if not isinstance(journal, CommandJournal):
            return []

        unresolved = journal.unresolved_sessions()

        # La reconciliación corta restos físicos y conserva todos los pendientes.
        # Un registro corrupto jamás se interpreta como autorización nueva.
        self.coordinator.reconcile_startup(unresolved)
        return unresolved


    def tick(self):
        """Consulta ordenes y comunica actividad de la sesion."""

        pending_error = None
        try:
            self.coordinator.retry_pending_confirmation()
        except (ConnectionError, TimeoutError, OSError) as exc:
            pending_error = exc
        orders = self.control.commands(self.config.box_id)

        for command in orders:
            try:
                if not self.configuration_ready and command.kind == "inicio":
                    # El servidor vuelve a entregar la orden mientras siga vigente.
                    continue
                if not self.capture_allowed and command.kind == "inicio":
                    self.coordinator.reject_start(command)
                    continue
                self.coordinator.handle_command(command)
            except (StaleCommand, AckRejected):
                continue
            except StopCaptureError as exc:
                pending_error = exc
                continue

        session_id = self.coordinator.session_id

        if session_id is None:
            self._last_heartbeat_at = None
            self._heartbeat_session_id = None
            if pending_error is not None:
                raise pending_error
            return

        now = self.clock()

        if session_id != self._heartbeat_session_id:
            self._last_heartbeat_at = None
            self._heartbeat_session_id = session_id

        if (
            self._last_heartbeat_at is None
            or now - self._last_heartbeat_at >= self.heartbeat_interval
        ):
            self.coordinator.heartbeat()
            self._last_heartbeat_at = self.clock()
        if pending_error is not None:
            raise pending_error

    def run(self, stop_event=None):
        """Ejecuta el ciclo y tolera fallos temporales de transporte."""

        # Revisar sesiones anteriores antes de aceptar ordenes.
        self.check_startup_recovery()

        stop_event = (
            stop_event
            if stop_event is not None
            else threading.Event()
        )

        consecutive_failures = 0

        try:
            while not stop_event.is_set():
                try:
                    self.tick()

                except StopCaptureError:
                    consecutive_failures += 1
                    if consecutive_failures >= self.max_control_failures:
                        raise

                except (
                    TimeoutError,
                    ConnectionError,
                    OSError,
                    httpx.RequestError,
                ) as exc:
                    consecutive_failures += 1
                    # La vigilancia local del término autorizado sigue activa.
                    # El transporte puede recuperarse sin terminar la captura.
                else:
                    consecutive_failures = 0

                stop_event.wait(self.poll_interval)
        finally:
            # También cerrar ante stop_event, errores de captura o Ctrl+C.
            self.coordinator.shutdown_after_control_failure()
