"""Runtime real con OBS, PCM y servidor simulados; sin captura institucional."""
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from psycode_agent import runtime
from psycode_agent.audio_chunker import save_fragment
from psycode_agent.config import AgentConfig
from psycode_agent.domain import Command
from psycode_agent.fragment_store import FragmentStore
from psycode_agent.process_supervision import update_gate
from psycode_agent.upload_worker import UploadWorker


@pytest.mark.parametrize(("lost_receipt", "frozen"), [(False, False), (True, False), (True, True)])
def test_runtime_preserves_pending_audio_until_start_receipt(tmp_path, monkeypatch, lost_receipt, frozen):
    config = AgentConfig("box-3", "127.0.0.1", 4455, "synthetic", "rtsp://synthetic", 10, 1,
        backend_url="http://127.0.0.1", websocket_url="ws://127.0.0.1/ws/v1/agents",
        agent_token="synthetic", agent_state_root=str(tmp_path), control_tick_interval=.01)
    now = datetime.now(timezone.utc)
    command = Command(uuid4(), uuid4(), "box-3", "inicio", now - timedelta(seconds=1),
                      now + timedelta(minutes=1))
    audio_saved, reviewed, ack_entered, release_ack, uploaded = (threading.Event() for _ in range(5))
    stop = threading.Event()
    timeout = 10
    calls, errors, ack_calls = [], [], []
    control = Mock(connection=None, _error=None, last_status=0)
    control.commands.side_effect = lambda box: [command] if not ack_calls else []
    controller = Mock()
    controller.status.return_value = {"recording": False, "streaming": False}

    def open_control():
        control.connection = object()
        return {"capabilities": ["audio.v1"], "heartbeat_interval": 30}

    def ack(*args, **kwargs):
        ack_calls.append(kwargs)
        ack_entered.set()
        assert release_ack.wait(2 * timeout)
        if lost_receipt and len(ack_calls) == 1:
            raise TimeoutError("synthetic lost receipt")

    control.open.side_effect = open_control
    control.acknowledge.side_effect = ack

    def capture(*, config, session_id, runner, stop_event, on_fragment_saved, **kwargs):
        runner.first_audio_at = datetime.now(timezone.utc)
        runner.audio_ready.set()
        output = tmp_path / "fragments" / str(session_id)
        metadata = save_fragment(output, config.box_id, session_id, 0, b"\0\0" * 16000,
                                 runner.first_audio_at)
        on_fragment_saved(metadata)
        audio_saved.set()
        assert stop_event.wait(2 * timeout)
        return output

    def upload(**kwargs):
        calls.append(kwargs)
        uploaded.set()
        return {"estado": "aceptado", "box": config.box_id, "session_id": kwargs["session_id"],
                "secuencia": kwargs["sequence"], "formato": "wav", "checksum": kwargs["checksum"],
                "size_bytes": Path(kwargs["file_path"]).stat().st_size}

    client = SimpleNamespace(config=config, upload_fragment=upload)

    def global_worker(queue, **kwargs):
        original = queue.process_pending
        def process():
            result = original()
            if audio_saved.is_set():
                reviewed.set()
            return result
        queue.process_pending = process
        return UploadWorker(queue, interval_seconds=.01, **kwargs)

    monkeypatch.setattr(runtime, "WebSocketControl", lambda cfg: control)
    monkeypatch.setattr(runtime, "OBSController", lambda cfg: controller)
    monkeypatch.setattr(runtime, "BackendClient", lambda cfg: client)
    monkeypatch.setattr(runtime, "UploadWorker", global_worker)
    monkeypatch.setattr(runtime, "sys", SimpleNamespace(frozen=frozen))
    monkeypatch.setattr(runtime.random, "uniform", lambda *args: 0)
    monkeypatch.setattr("psycode_agent.session_coordinator.OBSController", lambda cfg: controller)
    monkeypatch.setattr("psycode_agent.capture_runner.BackendClient", lambda cfg: client)
    monkeypatch.setattr("psycode_agent.capture_runner.capture_audio", capture)

    def run():
        try:
            runtime.run(config, stop)
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    try:
        assert ack_entered.wait(timeout)
        assert audio_saved.wait(timeout)
        assert reviewed.wait(timeout)
        if frozen:
            with update_gate(tmp_path) as idle:
                assert not idle
        store = FragmentStore(tmp_path / "fragments")
        assert calls == []
        item, = store.pending()
        original_bytes = item["audio_path"].read_bytes()
        assert item["metadata"]["attempts"] == 0
        release_ack.set()
        assert uploaded.wait(timeout)
        if frozen:
            with update_gate(tmp_path) as idle:
                assert not idle
    finally:
        release_ack.set()
        stop.set()
        thread.join(timeout)
    assert not thread.is_alive() and errors == []
    if frozen:
        with update_gate(tmp_path) as idle:
            assert idle
    assert len(calls) == 1
    assert len(original_bytes) > 32000
    assert store.pending() == []
    if lost_receipt:
        assert len(ack_calls) == 2 and ack_calls[0] == ack_calls[1]
