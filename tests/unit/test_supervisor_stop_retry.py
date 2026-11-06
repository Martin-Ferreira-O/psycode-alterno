"""STOP independiente con fallo transitorio de OBS."""

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from uuid import uuid4


def test_supervisor_reintenta_stop_si_obs_falla(tmp_path):
    session_id = str(uuid4())
    identity = {
        "version": 1,
        "box": "box-3",
        "session_id": session_id,
        "lease_id": str(uuid4()),
    }

    root = tmp_path / "box-3" / "supervisor"
    root.mkdir(parents=True)

    lease = root / f"{session_id}.lease.json"
    lease.write_text(json.dumps({
        **identity,
        "authorized_end": (
            datetime.now(timezone.utc) + timedelta(minutes=2)
        ).isoformat(),
    }), encoding="utf-8")

    (root / "active.json").write_text(
        json.dumps(identity), encoding="utf-8"
    )

    attempts = tmp_path / "stop-attempts.txt"
    marker = tmp_path / "obs-stopped.txt"

    child = r"""
import sys
from pathlib import Path
from types import SimpleNamespace
from psycode_agent.supervisor_worker import IndependentSupervisor

root = Path(sys.argv[1])
lease = Path(sys.argv[2])
attempts = Path(sys.argv[3])
marker = Path(sys.argv[4])

class SimulatedOBS:
    def __init__(self, config):
        pass

    def connect(self):
        pass

    def stop_capture(self):
        count = int(attempts.read_text()) + 1 if attempts.exists() else 1
        attempts.write_text(str(count), encoding="utf-8")
        if count == 1:
            raise RuntimeError("OBS_TEMPORARILY_UNAVAILABLE")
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

IndependentSupervisor(
    config,
    lease,
    controller_factory=SimulatedOBS,
    heartbeat_timeout=0.4,
).run(interval=0.05)
"""

    result = subprocess.run(
        [
            sys.executable, "-c", child,
            str(tmp_path), str(lease),
            str(attempts), str(marker),
        ],
        capture_output=True,
        text=True,
        timeout=8,
    )

    assert result.returncode == 0, result.stderr
    assert marker.exists(), "OBS simulado no recibio STOP"
    assert int(attempts.read_text()) >= 2

    status = json.loads(
        (root / f"{session_id}.status.json").read_text(
            encoding="utf-8"
        )
    )

    assert status["stop_state"] == "confirmed"
    assert status["stop_reason"] == "AGENT_UNRESPONSIVE"

    print(
        f"\nIntentos de STOP: {attempts.read_text()}"
        f"\nEstado final: {status['stop_state']}"
    )
