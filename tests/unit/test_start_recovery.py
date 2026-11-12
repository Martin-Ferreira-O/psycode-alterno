import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from psycode_agent.domain import Command

from psycode_agent.command_journal import CommandJournal
from psycode_agent.session_coordinator import SessionCoordinator


class StartRecoveryTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.config = SimpleNamespace(box_id="box-5")
        self.control = Mock()
        self.runner_factory = Mock()
        self.journal = CommandJournal(self.temp.name, "box-5")

        now = datetime.now(timezone.utc)

        self.command = Command(
            command_id=uuid4(),
            session_id=uuid4(),
            box="box-5",
            kind="inicio",
            scheduled_start=now - timedelta(minutes=1),
            scheduled_end=now + timedelta(hours=1),
        )

        self.journal.prepare(self.command)

    def coordinator(self):
        return SessionCoordinator(
            config=self.config,
            control=self.control,
            runner_factory=self.runner_factory,
            journal=self.journal,
        )

    def mark_executed(self):
        self.journal.mark_executed(
            self.command,
            occurred_at=datetime.now(timezone.utc),
        )

    def test_inicio_preparado_se_cierra_sin_reabrir_microfono(self):
        coordinator = self.coordinator()
        coordinator.handle_command(self.command)
        self.runner_factory.assert_not_called()
        self.control.interrupted.assert_not_called()
        self.assertFalse(self.journal.start_confirmed(self.command.session_id))
        self.assertEqual(self.control.acknowledge.call_args.kwargs["error_code"], "AGENT_START_FAILED")

    def test_inicio_ejecutado_reenvia_evidencia_y_conserva_fin_fisico(self):
        self.mark_executed()
        original = self.journal.get(self.command.command_id)["occurred_at"]
        coordinator = self.coordinator()
        for _ in range(2):
            self.assertEqual(coordinator.handle_command(self.command), self.command.session_id)
        self.runner_factory.assert_not_called()
        self.control.interrupted.assert_not_called()
        self.control.acknowledge.assert_called_once_with(
            "box-5", self.command.command_id, occurred_at=datetime.fromisoformat(original))
        self.assertTrue(self.journal.start_confirmed(self.command.session_id))
        self.assertEqual(coordinator.local_state.get(self.command.session_id)["reason_code"], "RECOVERY_STOPPED")

    def test_inicio_confirmado_no_se_ejecuta_otra_vez(self):
        self.mark_executed()
        self.journal.mark_acknowledged(self.command)
        coordinator = self.coordinator()
        self.assertEqual(coordinator.handle_command(self.command), self.command.session_id)
        self.control.acknowledge.assert_not_called()
        self.control.interrupted.assert_not_called()
        self.runner_factory.assert_not_called()

    def test_reintenta_el_mismo_ack_si_falla_transporte(self):
        self.mark_executed()
        self.control.acknowledge.side_effect = [TimeoutError("Backend no disponible"), None]
        coordinator = self.coordinator()
        with self.assertRaises(TimeoutError):
            coordinator.handle_command(self.command)
        self.assertFalse(self.journal.start_confirmed(self.command.session_id))
        coordinator.handle_command(self.command)
        first, second = self.control.acknowledge.call_args_list
        self.assertEqual(first, second)
        self.runner_factory.assert_not_called()


if __name__ == "__main__":
    unittest.main()
