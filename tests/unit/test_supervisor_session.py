import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from psycode_agent.command_journal import CommandJournal
from psycode_agent.domain import Command
from psycode_agent.supervisor_session import SupervisorSession


class FakeProcess:
    def __init__(self):
        self.pid = 12345

    def poll(self):
        return None


def setup_session(tmp_path, *, prepared=True):
    now = datetime.now(timezone.utc)
    command = Command(
        uuid4(), uuid4(), "box-3", "inicio",
        now - timedelta(seconds=5),
        now + timedelta(minutes=1),
    )
    config = SimpleNamespace(
        box_id="box-3",
        agent_state_root=str(tmp_path),
    )
    if prepared:
        CommandJournal(tmp_path, "box-3").prepare(command)

    launches = []

    def launch(argv, **kwargs):
        launches.append((argv, kwargs))
        root = tmp_path / "box-3" / "supervisor"
        lease = json.loads(
            (root / (str(command.session_id) + ".lease.json")).read_text()
        )
        (root / (str(command.session_id) + ".status.json")).write_text(
            json.dumps({
                "session_id": str(command.session_id),
                "lease_id": lease["lease_id"],
                "stop_state": "watching",
            }),
            encoding="utf-8",
        )
        return FakeProcess()

    return SupervisorSession(config, command, launcher=launch), launches


def test_lanza_supervisor_con_orden_preparada(tmp_path):
    session, launches = setup_session(tmp_path)
    session.start()

    assert len(launches) == 1
    assert "psycode_agent.supervisor_worker" in launches[0][0]
    assert session.active_path.exists()

    session.retire()
    assert not session.active_path.exists()


def test_rechaza_inicio_sin_orden_registrada(tmp_path):
    session, launches = setup_session(tmp_path, prepared=False)

    with pytest.raises(RuntimeError, match="SUPERVISOR_COMMAND_NOT_PREPARED"):
        session.start()

    assert launches == []


def test_heartbeat_y_stop_son_idempotentes(tmp_path):
    session, _ = setup_session(tmp_path)
    session.start()

    session.pulse(force=True)
    data = json.loads(session.heartbeat_path.read_text())
    assert data["sequence"] == 1
    assert data["stop_requested"] is False

    session.request_stop(capture_fault="AGENT_PCM_STALLED")
    session.request_stop(capture_fault="AGENT_PCM_STALLED")

    data = json.loads(session.heartbeat_path.read_text())
    assert data["sequence"] == 2
    assert data["stop_requested"] is True
    assert data["capture_fault"] == "AGENT_PCM_STALLED"


def test_no_superpone_supervisores(tmp_path):
    session, _ = setup_session(tmp_path)
    session.start()

    another, launches = setup_session(tmp_path)

    with pytest.raises(RuntimeError, match="SUPERVISOR_RECOVERY_REQUIRED"):
        another.start()

    assert launches == []
    assert session.active_path.exists()

def test_detecta_proceso_supervisor_terminado(tmp_path):
    session, _ = setup_session(tmp_path)
    session.start()

    session.process.poll = lambda: 1

    with pytest.raises(RuntimeError, match="SUPERVISOR_PROCESS_EXITED"):
        session.pulse(force=True)
