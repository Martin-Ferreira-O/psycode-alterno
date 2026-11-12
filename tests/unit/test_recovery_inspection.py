import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from psycode_agent.domain import Command

from psycode_agent.command_journal import CommandJournal
from psycode_agent.session_coordinator import SessionCoordinator


class RecoveryInspectionTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.config = SimpleNamespace(box_id="box-5", agent_state_root=self.temp.name)
        self.control = Mock()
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

        self.coordinator = SessionCoordinator(
            config=self.config,
            control=self.control,
            journal=self.journal,
        )

    def test_inspecciona_orden_ejecutada_con_el_micrófono_liberado(self):
        self.journal.prepare(self.command)
        self.journal.mark_executed(self.command, occurred_at=datetime.now(timezone.utc))

        result = self.coordinator.inspect_recovery(self.command)

        self.assertEqual(result["journal_state"], "executed")
        self.assertTrue(result["requires_reconciliation"])

    def test_inspecciona_orden_preparada(self):
        self.journal.prepare(self.command)
        self.assertEqual(self.coordinator.inspect_recovery(self.command)["journal_state"], "prepared")

    def test_omite_el_bloqueo_si_no_existe_la_orden(self):
        with patch("psycode_agent.session_coordinator.wait_until_idle") as check:
            self.assertIsNone(self.coordinator.inspect_recovery(self.command))
        check.assert_not_called()

    def test_requiere_liberacion_del_micrófono_para_inspeccionar(self):
        self.journal.prepare(self.command)
        with (patch("psycode_agent.session_coordinator.wait_until_idle",
                    side_effect=RuntimeError("MICROPHONE_CLOSE_UNCONFIRMED")),
              self.assertRaisesRegex(RuntimeError, "MICROPHONE_CLOSE_UNCONFIRMED")):
            self.coordinator.inspect_recovery(self.command)


if __name__ == "__main__":
    unittest.main()
