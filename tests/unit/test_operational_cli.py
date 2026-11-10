import json
import os
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from psycode_agent import __main__ as cli
from psycode_agent.audio_chunker import save_fragment
from psycode_agent.command_journal import CommandJournal
from psycode_agent.config import AgentConfig
from psycode_agent.domain import Command


def configuration(tmp_path, monkeypatch, action):
    config = AgentConfig('box-3', '127.0.0.1', 4455, 'synthetic', 'rtsp://synthetic', 10, 1,
        agent_state_root=str(tmp_path), backend_url='https://synthetic.example',
        websocket_url='wss://synthetic.example/ws/v1/agents', agent_token='synthetic')
    monkeypatch.setattr(cli.AgentConfig, 'from_env', lambda: config)
    monkeypatch.setattr('sys.argv', ['psycode-agent', action])
    return config


@pytest.mark.parametrize('status', [{'recording': True, 'streaming': False},
                                   {'recording': False, 'streaming': True}, {}])
def test_cleanup_does_not_remove_recording_without_proven_idle_obs(tmp_path, monkeypatch, status):
    configuration(tmp_path, monkeypatch, 'cleanup-recordings')
    root = tmp_path / 'recordings'
    root.mkdir()
    recording = root / 'synthetic.mkv'
    recording.write_bytes(b'synthetic fixture')
    old = time.time() - 10 * 86400
    os.utime(recording, (old, old))
    controller = Mock()
    controller.status.return_value = status
    monkeypatch.setattr(cli, 'OBSController', lambda cfg: controller)
    with pytest.raises(RuntimeError, match='AGENT_OBS_NOT_IDLE'):
        cli.main()
    assert recording.exists()
    controller.disconnect.assert_called_once()


def test_retry_uploads_negotiates_v2_before_resetting_attempts(tmp_path, monkeypatch, capsys):
    config = configuration(tmp_path, monkeypatch, 'retry-uploads')
    now = datetime.now(timezone.utc) - timedelta(minutes=2)
    command = Command(uuid4(), uuid4(), config.box_id, 'inicio', now, now + timedelta(minutes=1))
    journal = CommandJournal(tmp_path, config.box_id)
    journal.prepare(command)
    journal.mark_executed(command, now)
    journal.mark_acknowledged(command)
    folder = tmp_path / 'fragments' / str(command.session_id)
    temporal = dict(session_start_sample=0, session_end_sample=16000, new_audio_start_sample=0,
                    sample_rate=16000, chunk_samples=160000, overlap_samples=16000)
    save_fragment(folder, config.box_id, command.session_id, 0, b'\0\0' * 16000, now, temporal)
    path = folder / '000000.json'
    metadata = json.loads(path.read_text())
    metadata.update(attempts=3, operational_status='intervention')
    path.write_text(json.dumps(metadata))
    control = Mock()
    control.open.return_value = {'capabilities': ['audio.v1', 'audio.v2']}
    monkeypatch.setattr(cli, 'WebSocketControl', lambda cfg: control)
    def client(cfg):
        assert cfg.audio_v2 is True
        def upload(**kwargs):
            assert kwargs['temporal'] == temporal
            return dict(estado='aceptado', box=config.box_id, session_id=str(command.session_id),
                secuencia=0, formato='wav', checksum=metadata['checksum_sha256'],
                size_bytes=(folder / '000000.wav').stat().st_size)
        return SimpleNamespace(config=cfg, upload_fragment=upload)
    monkeypatch.setattr('psycode_agent.backend_client.BackendClient', client)
    cli.main()
    assert not (folder / '000000.wav').exists()
    assert json.loads(path.read_text())['status'] == 'accepted'
    control.close.assert_called_once()


def test_status_exposes_capture_observations_with_real_age(tmp_path, monkeypatch, capsys):
    from psycode_agent.filesystem import atomic_write_json
    configuration(tmp_path, monkeypatch, "status")
    target = tmp_path / "box-3" / "observations" / "current.json"
    atomic_write_json(target, {
        "box": "box-3", "version": 1,
        "observed_at": (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat(),
        "obs": {"state": "busy", "recording": True, "streaming": True},
        "capture": {"capture_state": "active", "pcm_progress": {"samples_received": 10}},
    })
    cli.main()
    result = json.loads(capsys.readouterr().out)
    observed = result["capture_observations"]
    assert observed["stale"] is True
    assert observed["observation_age_seconds"] >= 29
    assert observed["capture"]["pcm_progress"]["samples_received"] == 10
    assert not (tmp_path / "box-3" / "quarantine").exists()
