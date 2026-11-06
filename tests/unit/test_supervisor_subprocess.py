"""Prueba real entre procesos del supervisor independiente."""

import json
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from psycode_agent.supervisor_worker import IndependentSupervisor


def test_supervisor_proceso_independiente_sin_heartbeat(tmp_path):
    session_id = str(uuid4())
    lease_id = str(uuid4())

    root = tmp_path / "box-3" / "supervisor"
    root.mkdir(parents=True)

    identity = {
        "version": 1,
        "box": "box-3",
        "session_id": session_id,
        "lease_id": lease_id,
    }

    lease_path = root / f"{session_id}.lease.json"
    lease_path.write_text(
        json.dumps({
            **identity,
            "authorized_end": (
                datetime.now(timezone.utc) + timedelta(minutes=2)
            ).isoformat(),
        }),
        encoding="utf-8",
    )
    (root / "active.json").write_text(
        json.dumps(identity), encoding="utf-8"
    )

    stop_marker = tmp_path / "obs-stopped.txt"

    child_code = r"""
import sys
from pathlib import Path
from types import SimpleNamespace
from psycode_agent.supervisor_worker import IndependentSupervisor

root = Path(sys.argv[1])
lease = Path(sys.argv[2])
marker = Path(sys.argv[3])

class SimulatedOBS:
    def __init__(self, config):
        pass

    def connect(self):
        pass

    def stop_capture(self):
        marker.write_text("STOP", encoding="utf-8")

    def status(self):
        active = not marker.exists()
        return {"recording": active, "streaming": active}

    def disconnect(self):
        pass

config = SimpleNamespace(
    agent_state_root=str(root),
    box_id="box-3",
)

supervisor = IndependentSupervisor(
    config,
    lease,
    controller_factory=SimulatedOBS,
    heartbeat_timeout=0.5,
)
supervisor.run(interval=0.05)
"""

    started = time.perf_counter()

    result = subprocess.run(
        [
            sys.executable,
            "-c",
            child_code,
            str(tmp_path),
            str(lease_path),
            str(stop_marker),
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )

    elapsed = time.perf_counter() - started

    assert result.returncode == 0, result.stderr
    assert stop_marker.read_text(encoding="utf-8") == "STOP"

    status = json.loads(
        (root / f"{session_id}.status.json").read_text(
            encoding="utf-8"
        )
    )

    assert status["stop_state"] == "confirmed"
    assert status["stop_reason"] == "AGENT_UNRESPONSIVE"
    assert elapsed < 8

    print(
        f"\nSupervisor independiente: STOP confirmado "
        f"en {elapsed:.3f} segundos"
    )
