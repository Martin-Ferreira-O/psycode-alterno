"""Fallos de red, cierres y sesiones siguientes con audio sintético."""
import json
import threading
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from psycode_agent import runtime
from psycode_agent.audio_chunker import save_fragment
from psycode_agent.backend_client import FragmentUploadError
from psycode_agent.command_journal import CommandJournal
from psycode_agent.config import AgentConfig
from psycode_agent.domain import Command
from psycode_agent.fragment_store import FragmentStore
from psycode_agent.session_coordinator import SessionCoordinator
from psycode_agent.session_state import SessionState
from psycode_agent.upload_queue import UploadQueue
from psycode_agent.upload_worker import UploadWorker


def config(root):
    return AgentConfig("box-3", "127.0.0.1", 4455, "synthetic", "rtsp://synthetic", 10, 1,
        backend_url="http://127.0.0.1", websocket_url="ws://127.0.0.1/ws/v1/agents",
        agent_token="synthetic", agent_state_root=str(root), reserve_bytes=1024,
        control_tick_interval=.001, control_max_failures=2)


def start_record(cfg, session_id):
    now = datetime.now(timezone.utc)
    command = Command(uuid4(), session_id, cfg.box_id, "inicio",
                      now - timedelta(seconds=1), now + timedelta(minutes=5))
    journal = CommandJournal(cfg.agent_state_root, cfg.box_id)
    journal.prepare(command)
    journal.mark_executed(command, now)
    journal.mark_acknowledged(command)
    return command


def receipt(cfg, data):
    return dict(estado="aceptado", box=cfg.box_id, session_id=data["session_id"],
        secuencia=data["sequence"], formato="wav", checksum=data["checksum"],
        size_bytes=Path(data["file_path"]).stat().st_size)


def test_failed_session_does_not_block_other_sessions_or_change_bytes(tmp_path):
    cfg = config(tmp_path)
    sessions = sorted([str(uuid4()), str(uuid4())])
    for sid in sessions:
        start_record(cfg, sid)
        for number in range(2):
            save_fragment(tmp_path / "fragments" / sid, cfg.box_id, sid, number,
                          b"\0\0" * 16000, datetime.now(timezone.utc))
    calls = []
    def upload(**data):
        calls.append((data["session_id"], data["sequence"]))
        if data["session_id"] == sessions[0]:
            raise FragmentUploadError("synthetic refusal", retryable=False)
        return receipt(cfg, data)
    store = FragmentStore(tmp_path / "fragments")
    original = {p: p.read_bytes() for p in (tmp_path / "fragments" / sessions[0]).glob("*.wav")}
    queue = UploadQueue(store, SimpleNamespace(config=cfg, upload_fragment=upload))
    assert queue.process_pending() == 2
    assert calls == [(sessions[0], 0), (sessions[1], 0), (sessions[1], 1)]
    assert queue.intervention_sessions == {sessions[0]}
    assert all(p.read_bytes() == audio for p, audio in original.items())
    assert queue.process_pending() == 0
    assert len(calls) == 3


def test_transient_retry_beyond_request_limit_preserves_identity(tmp_path):
    cfg = config(tmp_path)
    sid = str(uuid4())
    start_record(cfg, sid)
    metadata = save_fragment(tmp_path / "fragments" / sid, cfg.box_id, sid, 0,
                             b"\0\0" * 16000, datetime.now(timezone.utc))
    audio = tmp_path / "fragments" / sid / "000000.wav"
    original = audio.read_bytes()
    calls = []
    def upload(**data):
        calls.append({key: value for key, value in data.items() if key != "file_path"})
        assert audio.read_bytes() == original
        if len(calls) <= cfg.max_retries + 1:
            raise FragmentUploadError("synthetic outage")
        return receipt(cfg, data)
    queue = UploadQueue(FragmentStore(tmp_path / "fragments"), SimpleNamespace(config=cfg, upload_fragment=upload))
    for _ in range(cfg.max_retries + 1):
        assert queue.process_pending() == 0
        assert queue.transient_failure
    assert queue.process_pending() == 1
    assert all(call == calls[0] for call in calls)
    assert calls[0]["checksum"] == metadata["checksum_sha256"]
    assert not audio.exists()


def test_next_authorized_session_starts_while_stop_receipt_is_lost(tmp_path):
    cfg = replace(config(tmp_path), autonomous=False)
    journal = CommandJournal(tmp_path, cfg.box_id)
    control, controller = Mock(), Mock()
    runners = []
    class Runner:
        def __init__(self):
            self.stop_event = threading.Event()
            self.started = threading.Event()
            self.store = FragmentStore(tmp_path / "fragments")
            self.cut_at = None
            self.authorized_end = None
        def run(self, **kwargs):
            self.started.set()
            self.stop_event.wait(2)
        def stop(self):
            self.cut_at = datetime.now(timezone.utc)
            self.stop_event.set()
    def factory(cfg):
        runner = Runner()
        runners.append(runner)
        return runner
    coordinator = SessionCoordinator(cfg, control, controller=controller, runner_factory=factory, journal=journal)
    now = datetime.now(timezone.utc)
    first = Command(uuid4(), uuid4(), cfg.box_id, "inicio", now-timedelta(seconds=1), now+timedelta(minutes=5))
    cut = Command(uuid4(), first.session_id, cfg.box_id, "detencion", first.scheduled_start, now)
    second = Command(uuid4(), uuid4(), cfg.box_id, "inicio", now-timedelta(seconds=1), now+timedelta(minutes=5))
    coordinator.handle_command(first)
    assert runners[0].started.wait(1)
    def ack(box, command_id, **kwargs):
        if command_id == cut.command_id:
            raise TimeoutError("synthetic lost stop receipt")
    control.acknowledge.side_effect = ack
    with pytest.raises(TimeoutError):
        coordinator.handle_command(cut)
    original_end = coordinator.local_state.get(first.session_id)
    assert coordinator.session_id is None
    coordinator.handle_command(second)
    assert runners[1].started.wait(1)
    try:
        assert coordinator.session_id == second.session_id
        control.acknowledge.side_effect = None
        coordinator.retry_pending_confirmation()
        assert coordinator.session_id == second.session_id
        assert not runners[1].stop_event.is_set()
        assert coordinator.local_state.get(first.session_id) == original_end
        assert journal.get(cut.command_id)["occurred_at"] == original_end["capture_ended_at"]
    finally:
        coordinator.shutdown_after_control_failure()


def test_corrupt_local_end_does_not_block_healthy_queue(tmp_path):
    cfg = config(tmp_path)
    sid = str(uuid4())
    start_record(cfg, sid)
    states = SessionState(cfg)
    (states.root / (str(uuid4()) + ".json")).write_text("{synthetic truncated")
    states.record(sid, datetime.now(timezone.utc), -1, "SHUTDOWN")
    client = SimpleNamespace(config=cfg, confirm_capture_ended=lambda sid, *args: {"session_id": sid})
    queue = SimpleNamespace(client=client)
    UploadWorker(queue)._sync_local_ends()
    assert states.pending() == []
    assert len(list((states.root / "quarantine").glob("*.json"))) == 1


def test_capture_error_recovers_before_declaring_last_sequence(tmp_path):
    cfg = config(tmp_path)
    sid = uuid4()
    journal = CommandJournal(tmp_path, cfg.box_id)
    store = Mock()
    store.recover_session.return_value = {"busy": 0}
    store.last_sequence.return_value = 4
    runner = SimpleNamespace(store=store, cut_at=None, authorized_end=None)
    coordinator = SessionCoordinator(cfg, Mock(), controller=Mock(), journal=journal)
    local = coordinator._local_end(sid, runner)
    assert local["final_sequence"] == 4
    assert store.mock_calls[:2] == [(("recover_session"), (sid,), {}), (("last_sequence"), (sid,), {})]
    sid2 = uuid4()
    store.recover_session.return_value = {"busy": 1}
    assert coordinator._local_end(sid2, runner)["final_sequence"] is None


def test_runtime_reconnects_beyond_previous_failure_limit_and_keeps_uploader(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    stop = threading.Event()
    control = Mock(connection=None, _error=None, last_status=0)
    def opened():
        control.connection = object()
        return {"capabilities": ["audio.v1"], "heartbeat_interval": 30}
    control.open.side_effect = opened
    coordinator = Mock(session_id=None)
    coordinator.runner = None
    loop = SimpleNamespace(config=cfg, coordinator=coordinator, heartbeat_interval=30,
                           check_startup_recovery=Mock())
    ticks = []
    def tick():
        ticks.append(1)
        assert coordinator.shutdown_after_control_failure.call_count == 0
        if len(ticks) <= cfg.control_max_failures + 2:
            raise ConnectionError("synthetic WSS outage")
        stop.set()
    loop.tick = tick
    uploader = Mock(failure=None)
    monkeypatch.setattr(runtime, "WebSocketControl", lambda cfg: control)
    monkeypatch.setattr(runtime, "AgentLoop", lambda *args: loop)
    monkeypatch.setattr(runtime, "UploadWorker", lambda *args, **kwargs: uploader)
    monkeypatch.setattr(runtime, "ConnectivityJournal", lambda cfg: Mock())
    monkeypatch.setattr(runtime.random, "uniform", lambda *args: 0)
    runtime.run(cfg, stop)
    assert len(ticks) == cfg.control_max_failures + 3
    uploader.start.assert_called_once()
    coordinator.shutdown_after_control_failure.assert_called_once()


def test_runtime_low_disk_blocks_new_capture_but_runs_recovery_and_uploader(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    stop = threading.Event()
    now = datetime.now(timezone.utc)
    command = Command(uuid4(), uuid4(), cfg.box_id, "inicio", now-timedelta(seconds=1), now+timedelta(minutes=5))
    control = Mock(connection=None, _error=None, last_status=0)
    def opened():
        control.connection = object()
        return {"capabilities": ["audio.v1"], "heartbeat_interval": 30}
    control.open.side_effect = opened
    def commands(box):
        stop.set()
        return [command]
    control.commands.side_effect = commands
    controller = Mock()
    controller.status.return_value = {"recording": False, "streaming": False}
    guard = Mock()
    guard.check.return_value = {"must_stop": True, "free_bytes": 10, "operational_code": "DISK_LOW"}
    uploader = Mock(failure=None)
    monkeypatch.setattr(runtime, "WebSocketControl", lambda cfg: control)
    monkeypatch.setattr(runtime, "StorageGuard", lambda cfg: guard)
    monkeypatch.setattr(runtime, "UploadWorker", lambda *args, **kwargs: uploader)
    monkeypatch.setattr(runtime, "ConnectivityJournal", lambda cfg: Mock())
    monkeypatch.setattr("psycode_agent.session_coordinator.OBSController", lambda cfg: controller)
    runtime.run(cfg, stop)
    controller.status.assert_called_once()
    controller.start_capture.assert_not_called()
    uploader.start.assert_called_once()
    guard.release_for_close.assert_called()
    assert control.acknowledge.call_args.kwargs["success"] is False


def test_restart_stops_owned_obs_before_waiting_for_wss(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    sid = uuid4()
    start_record(cfg, sid)
    stop = threading.Event()
    controller = Mock()
    controller.status.side_effect = [
        {"recording": True, "streaming": True},
        {"recording": False, "streaming": False}]
    control = Mock(connection=None, _error=None)
    attempts = []
    def disconnected():
        attempts.append(1)
        assert controller.stop_capture.call_count == 1
        assert SessionState(cfg).get(sid)["final_sequence"] == -1
        if len(attempts) == 4:
            stop.set()
        raise ConnectionError("synthetic prolonged outage")
    control.open.side_effect = disconnected
    uploader = Mock(failure=None)
    monkeypatch.setattr(runtime, "WebSocketControl", lambda cfg: control)
    monkeypatch.setattr(runtime, "UploadWorker", lambda *args, **kwargs: uploader)
    monkeypatch.setattr(runtime, "ConnectivityJournal", lambda cfg: Mock())
    monkeypatch.setattr(runtime.random, "uniform", lambda *args: 0)
    monkeypatch.setattr("psycode_agent.session_coordinator.OBSController", lambda cfg: controller)
    runtime.run(cfg, stop)
    assert len(attempts) == 4
    controller.start_capture.assert_not_called()
    uploader.start.assert_called_once()


def test_local_end_part_preserves_original_time_and_receipt(tmp_path):
    cfg = config(tmp_path)
    sid = uuid4()
    states = SessionState(cfg)
    ended_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    data = dict(version=1, box=cfg.box_id, session_id=str(sid),
                capture_ended_at=ended_at.isoformat(), final_sequence=None,
                reason_code="SHUTDOWN")
    part = states.root / (str(sid) + ".json.part")
    part.write_text(json.dumps(data))
    assert states.get(sid) == data
    enriched = {**data, "final_sequence": 3, "receipt": {"session_id": str(sid)}}
    part.write_text(json.dumps(enriched))
    assert states.get(sid) == enriched
    assert states.pending() == []
    part.write_text(json.dumps({**enriched, "capture_ended_at": datetime.now(timezone.utc).isoformat()}))
    assert states.get(sid) == enriched
    assert list((states.root / "quarantine").glob("*.part"))
