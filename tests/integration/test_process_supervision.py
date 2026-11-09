"""Supervisión real de subprocesos sintéticos, sin OBS ni conectividad externa."""
import json
from pathlib import Path
import sys
import threading
import time

from psycode_agent import process_supervision as supervision


def test_crashed_process_is_restarted_and_stop_does_not_restart_it(tmp_path, monkeypatch):
    env = tmp_path / 'agent.env'
    root = tmp_path / 'state'
    env.write_text(f'AGENT_STATE_ROOT={root.as_posix()}\n')
    saved = root / 'fragments' / 'pending.wav'
    saved.parent.mkdir(parents=True)
    saved.write_bytes(b'synthetic pending bytes')
    launches = []
    def command(action, env_file):
        launches.append(action)
        script = 'raise SystemExit(17)' if len(launches) == 1 else 'from pathlib import Path; import sys; Path(sys.argv[1]).touch()'
        return [sys.executable, '-c', script, str(root / 'stop.request')]
    monkeypatch.setattr(supervision, 'application_command', command)
    supervision.supervise(env)
    assert launches == ['run', 'run']
    assert saved.read_bytes() == b'synthetic pending bytes'
    assert json.loads((root / 'supervisor-status.json').read_text())['state'] == 'stopped'


def test_rejected_access_waits_for_configuration_change_instead_of_retrying_auth(tmp_path, monkeypatch):
    env = tmp_path / 'agent.env'
    root = tmp_path / 'state'
    env.write_text(f'AGENT_STATE_ROOT={root.as_posix()}\n')
    launches = []
    stop = threading.Event()
    def command(action, env_file):
        launches.append(action)
        return [sys.executable, '-c', 'raise SystemExit(78)']
    monkeypatch.setattr(supervision, 'application_command', command)
    thread = threading.Thread(target=supervision.supervise, args=(env, stop))
    thread.start()
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                if json.loads((root / 'supervisor-status.json').read_text())['state'] == 'access_disabled':
                    break
            except (OSError, ValueError):
                pass
            time.sleep(.02)
        else:
            raise AssertionError('No se registró el rechazo de acceso')
        time.sleep(.1)
        assert launches == ['run']
        assert not supervision.request_stop(env, wait_seconds=0)
    finally:
        stop.set(); thread.join(5)
    assert not thread.is_alive()
    assert supervision.request_stop(env, wait_seconds=1)


def test_full_diagnostic_storage_does_not_orphan_child_or_block_shutdown(tmp_path, monkeypatch):
    from unittest.mock import Mock
    env = tmp_path / 'agent.env'
    root = tmp_path / 'state'
    env.write_text(f'AGENT_STATE_ROOT={root.as_posix()}\n')
    monkeypatch.setattr(supervision, 'atomic_write_json', Mock(side_effect=OSError('synthetic ENOSPC')))
    monkeypatch.setattr(supervision, 'application_command', lambda *args: [
        sys.executable, '-c', 'from pathlib import Path; import sys; Path(sys.argv[1]).touch()', str(root / 'stop.request'),
    ])
    supervision.supervise(env)
    assert supervision.request_stop(env, wait_seconds=1)
