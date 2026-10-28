import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from psycode_agent.domain import Command
from psycode_agent.session_coordinator import SessionCoordinator


@pytest.mark.parametrize("reason", ["expired", "revoked", "capture_failed"])
def test_late_start_receipt_cannot_reactivate_stopped_or_failed_capture(reason):
    config = SimpleNamespace(box_id="box-3", autonomous=True)
    runner = Mock(audio_ready=threading.Event(), stop_event=threading.Event(),
                  authorization_confirmed=threading.Event(), capture_finished=threading.Event())
    runner.stop.side_effect = runner.stop_event.set
    def capture(*args):
        runner.first_audio_at = datetime.now(timezone.utc)
        runner.audio_ready.set()
        runner.stop_event.wait(2)
        runner.capture_finished.set()
    runner.run.side_effect = capture
    controller, control = Mock(), Mock()
    coord = SessionCoordinator(config, control, controller=controller, runner_factory=lambda cfg: runner)
    now = datetime.now(timezone.utc)
    command = Command(uuid4(), uuid4(), config.box_id, "inicio", now - timedelta(seconds=1),
                      now + timedelta(seconds=.1 if reason == "expired" else 60))
    def ack(*args, **kwargs):
        if reason == "expired":
            assert runner.stop_event.wait(2)
        elif reason == "revoked":
            runner.stop()
        else:
            coord.capture_error = RuntimeError("synthetic capture failure")
    control.acknowledge.side_effect = ack
    try:
        with pytest.raises(RuntimeError, match="AGENT_START_INTERRUPTED"):
            coord.handle_command(command)
        assert coord.session_id is None
        assert not runner.authorization_confirmed.is_set()
        controller.start_capture.assert_called_once()
    finally:
        coord.shutdown_after_control_failure()
