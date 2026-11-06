import threading
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock
from uuid import uuid4

import pytest

from psycode_agent import session_coordinator as module
from psycode_agent.command_journal import CommandJournal
from psycode_agent.config import AgentConfig
from psycode_agent.domain import Command


def test_no_inicia_obs_si_supervisor_falla(tmp_path, monkeypatch):
    config = AgentConfig(
        "box-3", "127.0.0.1", 4455, "synthetic",
        "rtsp://synthetic", 10, 1,
        agent_state_root=str(tmp_path),
        autonomous=True,
        supervisor_enabled=True,
    )
    runner = Mock(
        stop_event=threading.Event(),
        audio_ready=threading.Event(),
        capture_finished=threading.Event(),
    )
    runner.supervisor_session = None
    runner.stop.side_effect = runner.stop_event.set

    controller = Mock()
    control = Mock()
    journal = CommandJournal(tmp_path, "box-3")
    coordinator = module.SessionCoordinator(
        config,
        control,
        controller=controller,
        runner_factory=lambda _: runner,
        journal=journal,
    )

    def fail_start(_):
        raise RuntimeError("SUPERVISOR_START_FAILED")

    monkeypatch.setattr(module.SupervisorSession, "start", fail_start)

    now = datetime.now(timezone.utc)
    command = Command(
        uuid4(), uuid4(), "box-3", "inicio",
        now - timedelta(seconds=1),
        now + timedelta(minutes=2),
    )

    with pytest.raises(RuntimeError, match="SUPERVISOR_START_FAILED"):
        coordinator.handle_command(command)

    controller.start_capture.assert_not_called()
    assert runner.stop_event.is_set()


def test_supervisor_arranca_antes_obs_y_cierra_fallo_parcial(
    tmp_path, monkeypatch
):
    events = []

    class FakeSupervisor:
        def __init__(self, config, command):
            self.session_id = str(command.session_id)
            self.root = tmp_path / "box-3" / "supervisor"

        def start(self):
            events.append("supervisor-start")

        def _current(self):
            return True

        def retire(self):
            events.append("supervisor-retire")

    monkeypatch.setattr(module, "SupervisorSession", FakeSupervisor)

    config = AgentConfig(
        "box-3", "127.0.0.1", 4455, "synthetic",
        "rtsp://synthetic", 10, 1,
        agent_state_root=str(tmp_path),
        autonomous=True,
        supervisor_enabled=True,
    )

    runner = Mock(
        stop_event=threading.Event(),
        capture_finished=threading.Event(),
    )
    runner.stop.side_effect = runner.stop_event.set

    controller = Mock()
    controller.status.return_value = {
        "recording": False,
        "streaming": False,
    }
    controller.connect.side_effect = lambda: events.append("obs-connect")

    def start_obs():
        events.append("obs-start")
        raise RuntimeError("OBS_PARTIAL")

    controller.start_capture.side_effect = start_obs
    controller.stop_capture.side_effect = (
        lambda: events.append("obs-stop")
    )

    journal = CommandJournal(tmp_path, config.box_id)
    coordinator = module.SessionCoordinator(
        config,
        Mock(),
        controller=controller,
        runner_factory=lambda _: runner,
        journal=journal,
    )

    now = datetime.now(timezone.utc)
    command = Command(
        uuid4(), uuid4(), config.box_id, "inicio",
        now - timedelta(seconds=1),
        now + timedelta(minutes=2),
    )

    with pytest.raises(RuntimeError, match="OBS_PARTIAL"):
        coordinator.handle_command(command)

    assert events == [
        "supervisor-start",
        "obs-connect",
        "obs-start",
        "obs-stop",
        "supervisor-retire",
    ]
    assert coordinator._supervisor is None
    assert runner.stop_event.is_set()


def test_autorizacion_vence_durante_start_supervisado(
    tmp_path, monkeypatch
):
    import threading
    from datetime import datetime, timedelta, timezone
    from unittest.mock import Mock
    from uuid import uuid4

    import pytest
    import psycode_agent.session_coordinator as module
    from psycode_agent.command_journal import CommandJournal
    from psycode_agent.config import AgentConfig
    from psycode_agent.domain import Command

    events = []

    class FakeSupervisor:
        def __init__(self, config, command):
            self.session_id = str(command.session_id)
            self.root = tmp_path / "box-3" / "supervisor"

        def start(self):
            events.append("supervisor-start")

        def _current(self):
            return True

        def retire(self):
            events.append("supervisor-retire")

    monkeypatch.setattr(module, "SupervisorSession", FakeSupervisor)

    config = AgentConfig(
        "box-3", "127.0.0.1", 4455,
        "synthetic", "rtsp://synthetic", 10, 1,
        agent_state_root=str(tmp_path),
        autonomous=True,
        supervisor_enabled=True,
    )

    runner = Mock(
        stop_event=threading.Event(),
        capture_finished=threading.Event(),
        audio_ready=threading.Event(),
    )
    runner.stop.side_effect = runner.stop_event.set

    controller = Mock()
    controller.status.return_value = {
        "recording": False,
        "streaming": False,
    }

    def delayed_start():
        events.append("obs-start")
        assert runner.stop_event.wait(2), (
            "No vencio la autorizacion durante START"
        )

    controller.start_capture.side_effect = delayed_start
    controller.stop_capture.side_effect = (
        lambda: events.append("obs-stop")
    )

    coordinator = module.SessionCoordinator(
        config,
        Mock(),
        controller=controller,
        runner_factory=lambda _: runner,
        journal=CommandJournal(tmp_path, config.box_id),
    )

    now = datetime.now(timezone.utc)
    command = Command(
        uuid4(), uuid4(), config.box_id, "inicio",
        now - timedelta(seconds=1),
        now + timedelta(seconds=0.4),
    )

    with pytest.raises(RuntimeError, match="AUTHORIZATION_EXPIRED"):
        coordinator.handle_command(command)

    assert runner.stop_event.is_set()
    controller.stop_capture.assert_called_once()
    controller.wait_for_audio_stream.assert_not_called()
    assert coordinator._supervisor is None

    assert events == [
        "supervisor-start",
        "obs-start",
        "obs-stop",
        "supervisor-retire",
    ]

    print("\nSTART vencido: OBS detenido, supervisor retirado")


def test_reinicio_retira_lease_antigua_solo_con_obs_detendido(tmp_path):
    import json
    from psycode_agent.session_coordinator import SessionCoordinator
    from psycode_agent.config import AgentConfig
    from psycode_agent.command_journal import CommandJournal

    cfg = AgentConfig(
        "box-3", "127.0.0.1", 4455, "synthetic", "rtsp://synthetic", 10, 1,
        agent_state_root=str(tmp_path), supervisor_enabled=True,
    )
    root = tmp_path / "box-3" / "supervisor"
    root.mkdir(parents=True)
    active = root / "active.json"
    active.write_text(json.dumps({
        "box": cfg.box_id, "session_id": str(uuid4()), "lease_id": str(uuid4()),
    }))
    controller = Mock()
    controller.status.return_value = {"recording": False, "streaming": False}
    coord = SessionCoordinator(cfg, Mock(), controller=controller,
                               journal=CommandJournal(tmp_path, cfg.box_id))
    assert coord.reconcile_startup([]) == []
    assert not active.exists()


def test_reinicio_no_retira_lease_si_obs_activo(tmp_path):
    import json
    from psycode_agent.session_coordinator import SessionCoordinator
    from psycode_agent.config import AgentConfig
    from psycode_agent.command_journal import CommandJournal

    cfg = AgentConfig(
        "box-3", "127.0.0.1", 4455, "synthetic", "rtsp://synthetic", 10, 1,
        agent_state_root=str(tmp_path), supervisor_enabled=True,
    )
    root = tmp_path / "box-3" / "supervisor"
    root.mkdir(parents=True)
    active = root / "active.json"
    active.write_text(json.dumps({
        "box": cfg.box_id, "session_id": str(uuid4()), "lease_id": str(uuid4()),
    }))
    controller = Mock()
    controller.status.return_value = {"recording": True, "streaming": True}
    coord = SessionCoordinator(cfg, Mock(), controller=controller,
                               journal=CommandJournal(tmp_path, cfg.box_id))
    with pytest.raises(RuntimeError, match="AGENT_OBS_BUSY_STARTUP"):
        coord.reconcile_startup([])
    assert active.exists()
