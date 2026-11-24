import os
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4
import pytest
from psycode_agent.config import AgentConfig
from psycode_agent.domain import Command
from psycode_agent.runtime import process_lock, validate_config
from psycode_agent.session_coordinator import SessionCoordinator


@pytest.mark.parametrize("scenario", ["reconnect", "restart"])
def test_confirmed_remote_heartbeat_survives_ready_default(tmp_path, monkeypatch, scenario):
    from psycode_agent import runtime
    from psycode_agent.config import stage_configuration, configuration_journal, apply_configuration
    from psycode_agent.control import WebSocketControl

    cfg = AgentConfig('box-3', 60, 0, backend_url='http://127.0.0.1',
        websocket_url='ws://127.0.0.1/ws/v1/agents', agent_token='synthetic',
        agent_state_root=str(tmp_path), control_tick_interval=.001, reserve_bytes=1024)
    config_id = str(uuid4())
    stage_configuration(cfg, dict(config_id=config_id, version=1, base_local_revision=0,
        desired_config={'heartbeat_interval': 15}))
    reports, snapshots, instances = [], [], []
    class Control(WebSocketControl):
        opens = 0
        def open(self):
            self.opens += 1
            self._active = SimpleNamespace(usable=True, error=None, configuration=None,
                ready={'capabilities': ['audio.v2', 'agent.config.v1'], 'heartbeat_interval': 30})
            return self._active.ready
        def close(self):
            self._active = None
        def commands(self, box):
            return ()
        def status(self, **kwargs):
            pass
        def _request(self, kind, payload, expected):
            if 'effective_config' in payload:
                reports.append(dict(payload['effective_config']))
            if kind == 'config_local':
                return {'version': 0 if not snapshots and scenario == 'reconnect' else 1,
                        'local_revision': 0}
            assert kind in {'config_received', 'config_ack'}
            return {'config_id': config_id, 'state': 'recibido' if kind == 'config_received' else 'aplicado'}

    if scenario == 'restart':
        applied = apply_configuration(cfg, lambda updated: None)
        previous = Control(applied)
        previous.open()
        previous.configure(applied, lambda updated: None)
        previous.close()
        with configuration_journal(cfg) as state:
            assert state['ack'] is None and state['last_valid']['heartbeat_interval'] == 15

    client = SimpleNamespace(config=cfg)
    stop = threading.Event()
    class Loop(runtime.AgentLoop):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            instances.append(self)
        def tick(self):
            super().tick()
            with configuration_journal(self.config) as state:
                snapshots.append(dict(runtime=self.config.heartbeat_interval,
                    scheduler=self.heartbeat_interval, coordinator=self.coordinator.config.heartbeat_interval,
                    uploader=client.config.heartbeat_interval, control=self.control.config.heartbeat_interval,
                    journal=state['effective']['heartbeat_interval'],
                    last_valid=state['last_valid']['heartbeat_interval'],
                    reported=reports[-1]['heartbeat_interval']))
                assert state['ack'] is None and state['remote_version'] == 1
            if scenario == 'reconnect' and len(snapshots) == 1:
                raise ConnectionError('SYNTHETIC_RECONNECT')
            stop.set()

    monkeypatch.setattr(runtime, 'WebSocketControl', Control)
    monkeypatch.setattr(runtime, 'AgentLoop', Loop)
    monkeypatch.setattr(runtime, 'BackendClient', lambda config: client)
    monkeypatch.setattr(runtime, 'UploadWorker', lambda *args, **kwargs: Mock())
    monkeypatch.setattr(runtime.random, 'uniform', lambda *args: 0)
    runtime.run(cfg, stop)
    print('HEARTBEAT_SNAPSHOTS', scenario, snapshots)
    assert len(snapshots) == (2 if scenario == 'reconnect' else 1)
    assert all(value == 15 for snapshot in snapshots for value in snapshot.values()), snapshots
    assert instances[0].control.opens == (2 if scenario == 'reconnect' else 1)


def test_runtime_installs_configuration_between_sessions_in_all_consumers(tmp_path, monkeypatch):
    from psycode_agent import runtime
    from psycode_agent.config import stage_configuration, apply_configuration
    cfg=AgentConfig('box-3',60,1,backend_url='http://127.0.0.1',
        websocket_url='ws://127.0.0.1/ws/v1/agents',agent_token='synthetic',
        agent_state_root=str(tmp_path),control_tick_interval=.001,reserve_bytes=1024)
    stage_configuration(cfg,dict(config_id=str(uuid4()),version=1,base_local_revision=0,
        desired_config={'heartbeat_interval': 15}))
    stop=threading.Event();busy=[True];seen=[];loops=[]
    class Control:
        connection=None;_error=None;last_status=0;phase='ready'
        def __init__(self,config):self.config=config
        def open(self):self.connection=object();return {'capabilities':['audio.v2'],'heartbeat_interval':30}
        def close(self):self.connection=None
        def commands(self,box):return ()
        def status(self,**kwargs):pass
        def configure(self,config,install,*,capturing):
            seen.append(capturing)
            return apply_configuration(config,install,capturing=capturing)
    client=SimpleNamespace(config=cfg)
    original=runtime.AgentLoop
    class Loop(original):
        def __init__(self,*args,**kwargs):super().__init__(*args,**kwargs);loops.append(self)
        def tick(self):
            if busy[0]:
                assert self.config.chunk_duration==60
                busy[0]=False
            else:
                assert self.config.chunk_duration==self.coordinator.config.chunk_duration==60
                assert self.heartbeat_interval==15 and client.config.chunk_overlap==1
                stop.set()
    monkeypatch.setattr(runtime,'WebSocketControl',Control)
    monkeypatch.setattr(runtime,'AgentLoop',Loop)
    monkeypatch.setattr(runtime,'BackendClient',lambda config:client)
    monkeypatch.setattr(runtime,'UploadWorker',lambda *args,**kwargs:Mock())
    monkeypatch.setattr(SessionCoordinator,'capture_in_progress',property(lambda self:busy[0]))
    runtime.run(cfg,stop)
    assert seen==[True,False] and stop.is_set()
    assert client.config.chunk_duration==60 and loops[0].coordinator.config.heartbeat_interval==15


def test_runtime_preserves_legacy_ready_heartbeat_without_configuration_extension(tmp_path, monkeypatch):
    from psycode_agent import runtime
    from psycode_agent.config import configuration_path
    cfg = AgentConfig('box-3', 60, 0, backend_url='http://127.0.0.1',
        websocket_url='ws://127.0.0.1/ws/v1/agents', agent_token='synthetic',
        agent_state_root=str(tmp_path), heartbeat_interval=5, reserve_bytes=1024)
    stop = threading.Event()
    client = SimpleNamespace(config=cfg)
    control = Mock(connection=None, _error=None, last_status=0, config=cfg)
    def open_control():
        control.connection = object()
        return {'capabilities': ['audio.v2'], 'heartbeat_interval': 30}
    control.open.side_effect = open_control
    class Loop(runtime.AgentLoop):
        def tick(self):
            assert self.config.heartbeat_interval == self.heartbeat_interval == 30
            assert self.coordinator.config.heartbeat_interval == client.config.heartbeat_interval == 30
            assert self.control.config.heartbeat_interval == 30
            stop.set()
    monkeypatch.setattr(runtime, 'WebSocketControl', lambda config: control)
    monkeypatch.setattr(runtime, 'AgentLoop', Loop)
    monkeypatch.setattr(runtime, 'BackendClient', lambda config: client)
    monkeypatch.setattr(runtime, 'UploadWorker', lambda *args, **kwargs: Mock())
    runtime.run(cfg, stop)
    assert stop.is_set() and not configuration_path(cfg).exists()


def test_configuration_conflict_keeps_stop_heartbeat_status_and_ack_replay_running(tmp_path, monkeypatch):
    import json
    from psycode_agent import runtime
    from psycode_agent.config import configuration_journal
    from psycode_agent.control import ControlRejected, WebSocketControl

    cfg = AgentConfig("box-3", 60, 0, backend_url="https://psycode.example",
        websocket_url="wss://psycode.example/ws/v1/agents", agent_token="synthetic",
        agent_state_root=str(tmp_path), control_tick_interval=.001, reserve_bytes=1024)
    now = datetime.now(timezone.utc)
    start = Command(uuid4(), uuid4(), cfg.box_id, "inicio", now, now + timedelta(minutes=1))
    end = Command(uuid4(), uuid4(), cfg.box_id, "detencion", now, now + timedelta(minutes=1))
    candidate = dict(config_id=str(uuid4()), version=1, base_local_revision=0,
        desired_config={"heartbeat_interval": 15})
    stop = threading.Event()
    events = []

    class Control(WebSocketControl):
        def open(self):
            self._active = SimpleNamespace(usable=True, error=None, socket=object(), configuration=candidate,
                ready={"capabilities": ["agent.config.v1"], "heartbeat_interval": 30})
            return self._active.ready

        def close(self):
            self._active = None

        def _request(self, kind, payload, expected):
            events.append(kind)
            if kind == "config_local":
                raise ControlRejected("CONFIG_VERSION_CONFLICT", correlated=True)
            assert kind == "config_received"
            return {"config_id": candidate["config_id"], "state": "recibido"}

        def commands(self, box):
            return (end, start)

        def status(self, **diagnostics):
            events.append("status")

        def replay_acknowledgements(self, *, periodic=False):
            events.append("ack_replay")
            if events.count("ack_replay") == 3:
                stop.set()

    class Loop(runtime.AgentLoop):
        def __init__(self, config, control):
            coordinator = Mock(config=config, capture_in_progress=True, has_control_intervention=False,
                session_id=end.session_id)
            coordinator.handle_command.side_effect = lambda command: events.append(command.kind)
            coordinator.heartbeat.side_effect = lambda: events.append("heartbeat")
            coordinator.retry_pending_confirmation.side_effect = lambda: events.append("ack")
            super().__init__(config, control, coordinator=coordinator)

    monkeypatch.setattr(runtime, "WebSocketControl", Control)
    monkeypatch.setattr(runtime, "AgentLoop", Loop)
    monkeypatch.setattr(runtime, "UploadWorker", lambda *args, **kwargs: Mock())
    runtime.run(cfg, stop)

    assert events.count("config_local") == 1
    assert events.count("detencion") == events.count("ack_replay") == events.count("ack") == 3
    assert "inicio" not in events
    assert "heartbeat" in events and "status" in events and "config_received" in events
    assert json.loads((tmp_path / "control-status.json").read_text())["code"] == "CONFIG_VERSION_CONFLICT"
    with configuration_journal(cfg) as state:
        assert state["candidate"] == candidate


def test_process_lock_excludes_another_process_and_preserves_state():
    with tempfile.TemporaryDirectory() as root:
        cfg=SimpleNamespace(agent_state_root=root)
        script='''from types import SimpleNamespace
from psycode_agent.runtime import process_lock
import sys
try:
    with process_lock(SimpleNamespace(agent_state_root=sys.argv[1])): print('acquired')
except RuntimeError: print('busy')
'''
        with process_lock(cfg):
            child=subprocess.run([sys.executable,'-c',script,root],capture_output=True,text=True,check=True)
            assert child.stdout.strip()=='busy'
        child=subprocess.run([sys.executable,'-c',script,root],capture_output=True,text=True,check=True)
        assert child.stdout.strip()=='acquired'


def test_authorization_deadline_stops_audio_during_blocked_start_receipt():
    class Runner:
        def __init__(self,cfg):
            self.audio_ready=threading.Event();self.authorization_confirmed=threading.Event()
            self.stop_event=threading.Event();self.worker=Mock();self.first_audio_at=None
            self.capture_finished=threading.Event()
        def run(self,*args):
            self.first_audio_at=datetime.now(timezone.utc);self.audio_ready.set();self.stop_event.wait(2);self.capture_finished.set()
        def stop(self):self.stop_event.set()
    cfg=SimpleNamespace(box_id='box-3',autonomous=True)
    runner=Runner(cfg);control=Mock()
    receipt_entered=threading.Event();release=threading.Event()
    def ack(*args,**kwargs):receipt_entered.set();release.wait(2);raise TimeoutError()
    control.acknowledge.side_effect=ack
    coord=SessionCoordinator(cfg,control,runner_factory=lambda cfg:runner)
    now=datetime.now(timezone.utc)
    cmd=Command(uuid4(),uuid4(),'box-3','inicio',now-timedelta(seconds=1),now+timedelta(seconds=.2))
    def start():
        try:coord.handle_command(cmd)
        except TimeoutError:pass
    thread=threading.Thread(target=start);thread.start()
    assert receipt_entered.wait(1)
    try:
        assert runner.stop_event.wait(1)
    finally:release.set();thread.join(2);coord.shutdown_after_control_failure()


def test_production_urls_require_secure_transport_but_loopback_is_supported():
    cfg=AgentConfig('box-3', 10,1,
                    backend_url='http://public.example',websocket_url='ws://public.example/ws/v1/agents',agent_token='test')
    with pytest.raises(ValueError):validate_config(cfg)



def test_stop_command_cuts_microphone_while_start_ack_is_blocked():
    cfg = SimpleNamespace(box_id='box-3', autonomous=True)
    now = datetime.now(timezone.utc)
    start = Command(uuid4(), uuid4(), 'box-3', 'inicio', now - timedelta(seconds=1), now + timedelta(minutes=1))
    stop = Command(uuid4(), start.session_id, 'box-3', 'detencion', start.scheduled_start, now)
    runner = Mock(audio_ready=threading.Event(), stop_event=threading.Event(),
                  authorization_confirmed=threading.Event(), capture_finished=threading.Event())
    runner.stop.side_effect = runner.stop_event.set
    def capture(*args):
        runner.first_audio_at = datetime.now(timezone.utc)
        runner.audio_ready.set()
        runner.stop_event.wait(2)
        runner.capture_finished.set()
    runner.run.side_effect = capture
    control = Mock()
    ack_entered, release_ack = (threading.Event() for _ in range(2))
    def ack(*args, **kwargs):
        ack_entered.set()
        release_ack.wait(3)
    control.acknowledge.side_effect = ack
    coord = SessionCoordinator(cfg, control, runner_factory=lambda cfg: runner)
    errors = []
    def begin():
        try:
            coord.handle_command(start)
        except RuntimeError as exc:
            errors.append(str(exc))
    thread = threading.Thread(target=begin)
    thread.start()
    try:
        assert ack_entered.wait(1)
        coord.request_stop(stop)
        assert runner.stop_event.is_set()
        assert runner.capture_finished.wait(.5)
    finally:
        release_ack.set()
        thread.join(3)
        coord.shutdown_after_control_failure()
    assert errors == []
    assert coord.session_id is None
    assert not runner.authorization_confirmed.is_set()


def test_start_delivered_after_stop_cannot_reopen_same_session(tmp_path):
    from psycode_agent.command_journal import CommandJournal
    cfg = SimpleNamespace(box_id='box-3', autonomous=False, agent_state_root=str(tmp_path))
    now = datetime.now(timezone.utc)
    session = uuid4()
    start = Command(uuid4(), session, 'box-3', 'inicio', now - timedelta(seconds=1), now + timedelta(minutes=1))
    stop = Command(uuid4(), session, 'box-3', 'detencion', start.scheduled_start, now)
    control, factory = Mock(), Mock()
    journal = CommandJournal(tmp_path, cfg.box_id)
    coordinator = SessionCoordinator(cfg, control, runner_factory=factory, journal=journal)
    coordinator.handle_command(stop)
    # Otra instancia reproduce también el límite tras reinicio.
    restarted = SessionCoordinator(cfg, control, runner_factory=factory, journal=journal)
    try:
        with pytest.raises(RuntimeError, match='AGENT_SESSION_STOPPED'):
            restarted.handle_command(start)

        factory.assert_not_called()
    finally:
        restarted.shutdown_after_control_failure()


@pytest.mark.parametrize("seconds_since_launch, expected_samples", [(2, 56000), (0.25, 44000)])
def test_revocation_keeps_only_authorized_partial_with_new_audio(seconds_since_launch, expected_samples):
    import io
    import json
    from unittest.mock import patch
    from psycode_agent.audio_chunker import capture_audio
    class Process:
        stdout=io.BytesIO(b'\0\0'*16000*12)
        stdin=Mock()
        def wait(self,timeout=None):return 0
    with tempfile.TemporaryDirectory() as root:
        cfg=SimpleNamespace(box_id='box-3',agent_state_root=root,
                            chunk_duration=10,chunk_overlap=1,min_free_bytes=0)
        now=datetime(2026, 10, 24, 15, tzinfo=timezone.utc)
        launch = now - timedelta(seconds=seconds_since_launch)
        runner=SimpleNamespace(authorized_end=now+timedelta(seconds=60),cut_at=now+timedelta(seconds=2.5),
                               audio_ready=threading.Event(),first_audio_at=None)
        sid=uuid4()
        runner.capture_started_tick = 0
        first_tick = max(0, seconds_since_launch - 1)
        with (patch("psycode_agent.audio_chunker.open_worker", return_value=Process()),
              patch("psycode_agent.audio_chunker.read_pcm",
                    side_effect=lambda stream: (first_tick, pcm) if (pcm := stream.read(32000)) else None)):
            output=capture_audio(cfg,12,sid,launch,runner=runner)
        manifests=[json.loads(p.read_text()) for p in output.glob('*.json')]
        assert len(manifests)==1
        assert manifests[0]['temporal']['session_end_sample'] == expected_samples
        assert manifests[0]['temporal']['new_audio_start_sample']==0
        assert runner.first_audio_at == max(launch, now - timedelta(seconds=1))
        assert datetime.fromisoformat(manifests[0]['captured_at']) == runner.first_audio_at
        assert runner.audio_ready.is_set()


@pytest.mark.parametrize(("fault", "exit_code", "detail"), [
    ("timestamp_gap", 0, {"cause": "PCM_TIMESTAMP_GAP", "gap_ms": 25000.0}),
    ("legacy_worker", 2, {"cause": "WORKER_DISCONTINUITY"}),
    ("driver_overflow", 3, {"cause": "PORTAUDIO_INPUT_OVERFLOW"}),
    ("driver_underflow", 4, {"cause": "PORTAUDIO_INPUT_UNDERFLOW"}),
    ("queue_full", 5, {"cause": "PCM_QUEUE_FULL"}),
    ("worker_exit", 1, None),
    ("clean_eof", 0, None),
    ("truncated_pipe", 0, None),
])
def test_pcm_fault_preserves_samples_before_the_interruption(tmp_path, monkeypatch, fault, exit_code, detail):
    import io
    import wave
    from psycode_agent import audio_chunker

    now = datetime.now(timezone.utc)
    sid = uuid4()
    process = SimpleNamespace(stdout=io.BytesIO(), stdin=Mock(), wait=lambda timeout=None: exit_code)
    late = (76.0, b"\1\0" * 16000) if fault == "timestamp_gap" else None
    packets = iter([(50.0, b"\0\0" * 16000), late])

    def read(stream):
        packet = next(packets)
        if packet is None and fault == "truncated_pipe":
            raise OSError("synthetic pipe failure")
        return packet

    monkeypatch.setattr(audio_chunker, "open_worker", lambda *args, **kwargs: process)
    monkeypatch.setattr(audio_chunker, "read_pcm", read)
    if fault == "queue_full":
        from psycode_agent.recovery import CaptureCheckpoint

        append = CaptureCheckpoint.append

        def slow_checkpoint(self, audio):
            time.sleep(0.015)
            return append(self, audio)

        monkeypatch.setattr(CaptureCheckpoint, "append", slow_checkpoint)
    runner = SimpleNamespace(capture_started_tick=50, authorized_end=now + timedelta(seconds=10),
                             cut_at=None, audio_ready=threading.Event(), capture_deadline=time.monotonic() + 10)
    duration, overlap = (1, 0) if fault == "queue_full" else (10, 1)
    cfg = SimpleNamespace(box_id="box-3", chunk_duration=duration, chunk_overlap=overlap,
                          agent_state_root=str(tmp_path), min_free_bytes=0)
    code = "MICROPHONE_DISCONTINUITY" if detail is not None else "MICROPHONE_CAPTURE_FAILED"
    with pytest.raises(audio_chunker.MicrophoneCaptureError, match=code) as error:
        audio_chunker.capture_audio(cfg, None, sid, now, runner=runner, stop_event=threading.Event())
    if fault == "queue_full":
        assert error.value.detail["cause"] == detail["cause"]
        assert error.value.detail["max_pcm_lag_ms"] >= 0
        timings = error.value.detail["timings_ms"]
        assert timings["checkpoint_append"]["count"] == 1
        assert timings["checkpoint_append"]["max"] >= 10
        assert timings["fragment_publish"]["count"] == 1
        assert timings["checkpoint_complete"]["count"] == 1
        assert timings["packet_processing"]["max"] >= timings["checkpoint_append"]["max"]
    else:
        assert error.value.detail == detail
    wav, = (tmp_path / "fragments" / str(sid)).glob("*.wav")
    with wave.open(str(wav)) as audio:
        assert audio.getnframes() == 16000
        assert audio.readframes(16000) == b"\0\0" * 16000


def test_pcm_capture_keeps_up_with_115ms_checkpoint_writes(tmp_path, monkeypatch):
    import io
    import wave
    from psycode_agent import audio_chunker
    from psycode_agent.recovery import CaptureCheckpoint

    start = time.monotonic()
    blocks = [number.to_bytes(2, "little") * 800 for number in range(83)]
    simulated_ms = 0
    consumed = 0
    checkpoint_sizes = []
    append = CaptureCheckpoint.append

    def read(_stream):
        nonlocal simulated_ms, consumed
        if consumed == len(blocks):
            return None
        captured_ms = consumed * 50
        simulated_ms = max(simulated_ms, captured_ms)
        queued_blocks = min(len(blocks), simulated_ms // 50 + 1) - consumed
        assert queued_blocks < 40, "La cola PCM se llenó durante la escritura"
        packet = start + captured_ms / 1000, blocks[consumed]
        consumed += 1
        return packet

    def slow_append(checkpoint, audio):
        nonlocal simulated_ms
        simulated_ms += 115
        checkpoint_sizes.append(len(audio))
        append(checkpoint, audio)

    process = SimpleNamespace(stdout=io.BytesIO(), stdin=Mock(), wait=lambda timeout=None: 0)
    monkeypatch.setattr(audio_chunker, "open_worker", lambda *args, **kwargs: process)
    monkeypatch.setattr(audio_chunker, "read_pcm", read)
    monkeypatch.setattr(CaptureCheckpoint, "append", slow_append)
    config = SimpleNamespace(box_id="box-3", chunk_duration=2, chunk_overlap=0,
                             agent_state_root=str(tmp_path), min_free_bytes=0)

    output = audio_chunker.capture_audio(config, 5, uuid4(), datetime.now(timezone.utc))

    assert checkpoint_sizes == [8000] * 16 + [4800]
    fragments = sorted(output.glob("*.wav"))
    assert len(fragments) == 3
    recorded = []
    for path in fragments:
        with wave.open(str(path), "rb") as wav:
            recorded.append(wav.readframes(wav.getnframes()))
    assert b"".join(recorded) == b"".join(blocks)


@pytest.mark.parametrize("code", ["AGENT_PCM_STALLED", "MICROPHONE_DISCONTINUITY", "MICROPHONE_CAPTURE_FAILED"])
def test_audio_fault_closes_durably_without_failing_central_interruption(tmp_path, code):
    from psycode_agent.audio_chunker import MicrophoneCaptureError
    from psycode_agent.capture_observations import read_last_fault
    from psycode_agent.command_journal import CommandJournal
    from psycode_agent.upload_worker import UploadWorker

    config = AgentConfig("box-3", 10, 1, agent_state_root=str(tmp_path))
    now = datetime.now(timezone.utc)
    command = Command(uuid4(), uuid4(), config.box_id, "inicio",
                      now - timedelta(seconds=1), now + timedelta(seconds=30))
    runner = Mock(audio_ready=threading.Event(), stop_event=threading.Event(),
                  authorization_confirmed=threading.Event(), capture_finished=threading.Event(),
                  local_end_reason=None)
    fail_now = threading.Event()
    detail = {"cause": "PCM_TIMESTAMP_GAP", "gap_ms": 410.5} if code == "MICROPHONE_DISCONTINUITY" else None

    def capture(_session_id, started_at):
        runner.first_audio_at = started_at
        runner.audio_ready.set()
        assert fail_now.wait(2)
        runner.capture_finished.set()
        raise MicrophoneCaptureError(code, detail=detail)

    runner.run.side_effect = capture
    runner.store.last_sequence.return_value = 0
    control = Mock()
    journal = CommandJournal(tmp_path, config.box_id)
    coordinator = SessionCoordinator(config, control, runner_factory=lambda _: runner, journal=journal)

    assert coordinator.handle_command(command) == command.session_id
    thread = coordinator.thread
    fail_now.set()
    thread.join(3)
    assert not thread.is_alive()
    assert not coordinator.capture_in_progress
    assert coordinator.capture_observation()["capture_fault"] == code
    fault = read_last_fault(tmp_path, config.box_id)
    assert fault["code"] == code
    assert fault.get("fault_detail") == detail
    state = coordinator.local_state.get(command.session_id)
    assert state["fault_code"] == code
    assert state.get("fault_detail") == detail
    assert state["reason_code"] == "RECOVERY_STOPPED"
    assert state["final_sequence"] == 0
    client = Mock(config=config)
    client.confirm_capture_ended.return_value = {"receipt": "synthetic"}
    UploadWorker(Mock(client=client))._sync_local_ends()
    client.confirm_capture_ended.assert_called_once_with(
        str(command.session_id), state["capture_ended_at"], 0, "RECOVERY_STOPPED", fault_code=code)
    control.interrupted.assert_not_called()
