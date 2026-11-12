import unittest
import threading
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from psycode_agent.agent_loop import AgentLoop
from psycode_agent.session_coordinator import SessionCoordinator


class SafeShutdownTests(unittest.TestCase):

    def setUp(self):
        self.config = SimpleNamespace(
            box_id="box-5",
            control_tick_interval=0.01,
            heartbeat_interval=30,
            control_max_failures=2,
        )

        self.control = Mock()

        self.coordinator = SessionCoordinator(
            config=self.config,
            control=self.control,
            stop_timeout=3,
        )

    def activate_session(self):
        self.coordinator.session_id = uuid4()
        self.coordinator.runner = Mock()
        self.coordinator.thread = Mock()
        self.coordinator.thread.is_alive.return_value = False
        return self.coordinator.runner

    def test_solicita_corte_antes_de_esperar_el_hilo(self):
        runner = self.activate_session()
        thread = self.coordinator.thread
        operations = Mock()
        operations.attach_mock(runner.stop, "stop")
        operations.attach_mock(thread.join, "join")

        self.coordinator.shutdown_after_control_failure()

        self.assertEqual([call[0] for call in operations.mock_calls], ["stop", "join"])
        thread.join.assert_called_once_with(timeout=3)

    def test_timeout_no_declara_cerrada_la_sesion(self):
        runner = self.activate_session()
        self.coordinator.thread.is_alive.return_value = True

        with self.assertRaisesRegex(RuntimeError, "AGENT_CAPTURE_STOP_TIMEOUT"):
            self.coordinator.shutdown_after_control_failure()

        runner.stop.assert_called_once()
        self.assertIsNotNone(self.coordinator.session_id)

    def test_cierra_el_micrófono_que_espera_el_ack_de_inicio(self):
        runner = Mock()
        self.coordinator._starting_session = uuid4()
        self.coordinator._starting_runner = runner

        self.coordinator.shutdown_after_control_failure()

        runner.stop.assert_called_once()
        self.assertFalse(self.coordinator.capture_in_progress)

    def test_cierre_idempotente(self):
        runner = self.activate_session()
        self.coordinator.shutdown_after_control_failure()
        self.coordinator.shutdown_after_control_failure()
        runner.stop.assert_called_once()
        self.assertIsNone(self.coordinator.session_id)

    def test_stop_event_cierra_la_sesion_activa(self):
        self.activate_session()
        runner = self.coordinator.runner
        stopped = threading.Event()

        def commands(box):
            stopped.set()
            return ()

        self.control.commands.side_effect = commands
        loop = AgentLoop(self.config, self.control, coordinator=self.coordinator)
        loop.run(stop_event=stopped)

        runner.stop.assert_called_once()

    def test_fallo_de_captura_cierra_microfono_antes_de_salir(self):
        runner = self.activate_session()
        self.coordinator.capture_error = RuntimeError("Falló la entrada")
        self.control.commands.return_value = ()
        loop = AgentLoop(self.config, self.control, coordinator=self.coordinator)

        with self.assertRaisesRegex(RuntimeError, "fallo tecnico"):
            loop.run()

        self.control.interrupted.assert_called_once()
        runner.stop.assert_called_once()

    def test_interrupcion_de_teclado_tambien_cierra_microfono(self):
        runner = self.activate_session()
        self.control.commands.side_effect = KeyboardInterrupt()
        loop = AgentLoop(self.config, self.control, coordinator=self.coordinator)

        with self.assertRaises(KeyboardInterrupt):
            loop.run()

        runner.stop.assert_called_once()


class AgentLoopShutdownTests(unittest.TestCase):

    def test_caida_larga_no_cierra_hasta_solicitud_local(self):
        config = SimpleNamespace(
            box_id="box-5",
            control_tick_interval=0.01,
            heartbeat_interval=30,
            control_max_failures=2,
        )

        control = Mock()
        stopped = threading.Event()
        calls = []
        def disconnected(box):
            calls.append(box)
            if len(calls) >= 4:
                stopped.set()
            raise TimeoutError("Backend no disponible")
        control.commands.side_effect = disconnected

        coordinator = Mock()
        coordinator.session_id = None

        loop = AgentLoop(
            config=config,
            control=control,
            coordinator=coordinator,
        )

        loop.run(stop_event=stopped)
        self.assertEqual(control.commands.call_count, 4)
        coordinator.shutdown_after_control_failure.assert_called_once()


if __name__ == "__main__":
    unittest.main()
