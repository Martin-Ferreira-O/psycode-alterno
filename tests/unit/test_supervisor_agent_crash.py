"""Verifica que el supervisor sobreviva a la terminacion del agente."""

import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from psycode_agent.filesystem import atomic_write_json


def test_supervisor_sobrevive_terminacion_del_agente(tmp_path):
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
    heartbeat = root / f"{session_id}.heartbeat.json"
    status = root / f"{session_id}.status.json"
    marker = tmp_path / "obs-stopped.txt"
    exited = tmp_path / "supervisor-exited.txt"
    spawn = tmp_path / "spawn.json"

    atomic_write_json(lease, {
        **identity,
        "authorized_end": (
            datetime.now(timezone.utc) + timedelta(seconds=60)
        ).isoformat(),
    })
    atomic_write_json(root / "active.json", identity)

    worker_script = tmp_path / "watchdog_process.py"
    worker_script.write_text(r'''
import sys
from pathlib import Path
from types import SimpleNamespace
from psycode_agent.supervisor_worker import IndependentSupervisor

root = Path(sys.argv[1])
lease = Path(sys.argv[2])
marker = Path(sys.argv[3])
exited = Path(sys.argv[4])

class FakeOBS:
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
    controller_factory=FakeOBS,
    heartbeat_timeout=0.8,
).run(interval=0.05)

exited.write_text("EXITED", encoding="utf-8")
''', encoding="utf-8")

    agent_script = tmp_path / "fake_agent_process.py"
    agent_script.write_text(r'''
import json
import subprocess
import sys
import time
from pathlib import Path
from psycode_agent.filesystem import atomic_write_json

root = Path(sys.argv[1])
lease = Path(sys.argv[2])
worker_script = Path(sys.argv[3])
marker = Path(sys.argv[4])
exited = Path(sys.argv[5])
spawn = Path(sys.argv[6])

data = json.loads(lease.read_text(encoding="utf-8"))
identity = {
    key: data[key]
    for key in ("version", "box", "session_id", "lease_id")
}

flags = (
    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    | getattr(subprocess, "DETACHED_PROCESS", 0)
)

with (root / "worker.stderr").open("wb") as errors:
    worker = subprocess.Popen(
        [
            sys.executable, str(worker_script),
            str(root.parent.parent), str(lease),
            str(marker), str(exited),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=errors,
        creationflags=flags,
        close_fds=True,
    )

atomic_write_json(spawn, {"pid": worker.pid})

sequence = 0
while True:
    atomic_write_json(
        root / f"{identity['session_id']}.heartbeat.json",
        {**identity, "sequence": sequence},
    )
    sequence += 1
    time.sleep(0.1)
''', encoding="utf-8")

    agent = subprocess.Popen(
        [
            sys.executable, str(agent_script),
            str(root), str(lease), str(worker_script),
            str(marker), str(exited), str(spawn),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )

    worker_pid = None
    try:
        ready_deadline = time.monotonic() + 6

        while time.monotonic() < ready_deadline:
            if spawn.exists():
                try:
                    worker_pid = json.loads(
                        spawn.read_text(encoding="utf-8")
                    )["pid"]
                except (OSError, ValueError, KeyError):
                    worker_pid = None

            try:
                hb = json.loads(heartbeat.read_text(encoding="utf-8"))
                state = json.loads(status.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                hb, state = {}, {}

            if (
                worker_pid is not None
                and hb.get("sequence", -1) >= 3
                and state.get("stop_state") == "watching"
            ):
                break

            if agent.poll() is not None:
                raise AssertionError("El agente simulado termino antes de tiempo")

            time.sleep(0.05)
        else:
            raise AssertionError("El supervisor no confirmo su arranque")

        assert not marker.exists()

        started = time.perf_counter()
        agent.kill()
        agent.wait(timeout=3)

        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if marker.exists() and exited.exists():
                break
            time.sleep(0.05)

        elapsed = time.perf_counter() - started

        assert marker.exists(), "OBS simulado no recibio STOP"
        assert exited.exists(), "El supervisor no termino correctamente"

        result = json.loads(status.read_text(encoding="utf-8"))
        assert result["stop_state"] == "confirmed"
        assert result["stop_reason"] == "AGENT_UNRESPONSIVE"
        assert elapsed < 3.0

        print(
            f"\nAgente principal: terminado"
            f"\nSupervisor: ejecuto STOP y finalizo"
            f"\nMotivo: {result['stop_reason']}"
            f"\nTiempo desde caida: {elapsed:.3f} s"
        )
    finally:
        if agent.poll() is None:
            agent.kill()
            agent.wait(timeout=3)

        if worker_pid is not None and not exited.exists():
            try:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/PID", str(worker_pid), "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=5,
                    )
                else:
                    os.kill(worker_pid, signal.SIGKILL)
            except (OSError, subprocess.TimeoutExpired):
                pass
