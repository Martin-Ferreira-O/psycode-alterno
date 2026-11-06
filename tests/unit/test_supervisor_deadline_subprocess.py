"""Prueba del vencimiento autorizado con supervisor externo activo."""

import json
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

from psycode_agent.filesystem import atomic_write_json


def test_deadline_corta_aunque_agente_envie_heartbeats(tmp_path):
    session_id = str(uuid4())
    lease_id = str(uuid4())
    authorized_end = (
        datetime.now(timezone.utc) + timedelta(seconds=2)
    )

    root = tmp_path / "box-3" / "supervisor"
    root.mkdir(parents=True)

    identity = {
        "version": 1,
        "box": "box-3",
        "session_id": session_id,
        "lease_id": lease_id,
    }

    lease = root / f"{session_id}.lease.json"
    heartbeat = root / f"{session_id}.heartbeat.json"
    marker = tmp_path / "obs-stopped.txt"

    atomic_write_json(lease, {
        **identity,
        "authorized_end": authorized_end.isoformat(),
    })
    atomic_write_json(root / "active.json", identity)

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

IndependentSupervisor(
    config,
    lease,
    controller_factory=SimulatedOBS,
    heartbeat_timeout=5.0,
).run(interval=0.05)
"""

    atomic_write_json(heartbeat, {
        **identity,
        "sequence": 0,
    })

    process = subprocess.Popen(
        [
            sys.executable, "-c", child_code,
            str(tmp_path), str(lease), str(marker),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    sequence = 0
    observed_at = None

    try:
        test_limit = time.monotonic() + 7

        while time.monotonic() < test_limit:
            if marker.exists():
                observed_at = datetime.now(timezone.utc)
                break

            if process.poll() is not None:
                break

            sequence += 1
            atomic_write_json(heartbeat, {
                **identity,
                "sequence": sequence,
            })
            time.sleep(0.1)

        return_code = process.wait(timeout=4)
        stderr = process.stderr.read()

    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)

    assert return_code == 0, stderr
    assert observed_at is not None, stderr
    assert marker.read_text(encoding="utf-8") == "STOP"
    assert sequence >= 5

    status = json.loads(
        (root / f"{session_id}.status.json").read_text(
            encoding="utf-8"
        )
    )

    assert status["stop_state"] == "confirmed"
    assert status["stop_reason"] == "AUTHORIZATION_ENDED"

    delay = (observed_at - authorized_end).total_seconds()

    assert delay >= -0.1
    assert delay < 3.0

    print(
        f"\nHeartbeats enviados: {sequence}"
        f"\nMotivo de corte: {status['stop_reason']}"
        f"\nRetraso respecto al vencimiento: {delay:.3f} s"
    )
