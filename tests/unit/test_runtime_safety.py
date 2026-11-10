import os
import subprocess
import sys
import tempfile
import threading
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
    runner=Runner(cfg);controller=Mock();control=Mock()
    receipt_entered=threading.Event();release=threading.Event()
    def ack(*args,**kwargs):receipt_entered.set();release.wait(2);raise TimeoutError()
    control.acknowledge.side_effect=ack
    coord=SessionCoordinator(cfg,control,controller=controller,runner_factory=lambda cfg:runner)
    now=datetime.now(timezone.utc)
    cmd=Command(uuid4(),uuid4(),'box-3','inicio',now-timedelta(seconds=1),now+timedelta(seconds=.2))
    def start():
        try:coord.handle_command(cmd)
        except TimeoutError:pass
    thread=threading.Thread(target=start);thread.start()
    assert receipt_entered.wait(1)
    try:
        assert runner.stop_event.wait(1)
        assert controller.stop_capture.call_count>=1
    finally:release.set();thread.join(2);coord.shutdown_after_control_failure()


def test_production_urls_require_secure_transport_but_loopback_is_supported():
    cfg=AgentConfig('box-3','127.0.0.1',4455,'test','rtsp://127.0.0.1:8554/sala3',10,1,
                    backend_url='http://public.example',websocket_url='ws://public.example/ws/v1/agents',agent_token='test')
    with pytest.raises(ValueError):validate_config(cfg)


def test_partial_obs_start_failure_still_attempts_both_output_shutdown():
    cfg = SimpleNamespace(box_id='box-3', autonomous=True)
    runner = Mock(stop_event=threading.Event())
    runner.stop.side_effect = runner.stop_event.set
    controller, control = Mock(), Mock()
    # OBS puede haber iniciado la grabación antes de fallar el streaming.
    controller.start_capture.side_effect = RuntimeError('synthetic partial OBS start')
    coord = SessionCoordinator(cfg, control, controller=controller, runner_factory=lambda cfg: runner)
    now = datetime.now(timezone.utc)
    command = Command(uuid4(), uuid4(), 'box-3', 'inicio', now - timedelta(seconds=1), now + timedelta(minutes=1))
    with pytest.raises(RuntimeError):
        coord.handle_command(command)
    controller.stop_capture.assert_called_once()
    assert runner.stop_event.is_set()
    assert coord._deadline_timer.finished.is_set()


def test_stop_command_cuts_obs_while_start_ack_is_blocked():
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
    controller, control = Mock(), Mock()
    ack_entered, release_ack, obs_stopped = (threading.Event() for _ in range(3))
    controller.stop_capture.side_effect = obs_stopped.set
    def ack(*args, **kwargs):
        ack_entered.set()
        release_ack.wait(3)
    control.acknowledge.side_effect = ack
    coord = SessionCoordinator(cfg, control, controller=controller, runner_factory=lambda cfg: runner)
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
        assert obs_stopped.wait(.5), 'OBS sigue activo esperando la red de control'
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
    controller, control, factory = Mock(), Mock(), Mock()
    controller.status.return_value = {'recording': False, 'streaming': False}
    journal = CommandJournal(tmp_path, cfg.box_id)
    coordinator = SessionCoordinator(cfg, control, controller=controller, runner_factory=factory, journal=journal)
    coordinator.handle_command(stop)
    # Otra instancia reproduce también el límite tras reinicio.
    restarted = SessionCoordinator(cfg, control, controller=controller, runner_factory=factory, journal=journal)
    try:
        with pytest.raises(RuntimeError, match='AGENT_SESSION_STOPPED'):
            restarted.handle_command(start)
        controller.start_capture.assert_not_called()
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
        def poll(self):return 0
        def wait(self,timeout=None):return 0
    with tempfile.TemporaryDirectory() as root:
        cfg=SimpleNamespace(box_id='box-3',agent_state_root=root,stream_url='rtsp://synthetic',
                            chunk_duration=10,chunk_overlap=1,audio_v2=True,min_free_bytes=0)
        now=datetime(2026, 10, 24, 15, tzinfo=timezone.utc)
        launch = now - timedelta(seconds=seconds_since_launch)
        runner=SimpleNamespace(authorized_end=now+timedelta(seconds=60),cut_at=now+timedelta(seconds=2.5),
                               audio_ready=threading.Event(),first_audio_at=None)
        sid=uuid4()
        with (patch('psycode_agent.audio_chunker.subprocess.Popen', return_value=Process()),
              patch('psycode_agent.audio_chunker.datetime', wraps=datetime) as clock):
            clock.now.return_value = now
            output=capture_audio(cfg,12,sid,launch,runner=runner)
        manifests=[json.loads(p.read_text()) for p in output.glob('*.json')]
        assert len(manifests)==1
        assert manifests[0]['temporal']['session_end_sample'] == expected_samples
        assert manifests[0]['temporal']['new_audio_start_sample']==0
        assert runner.first_audio_at == max(launch, now - timedelta(seconds=1))
        assert datetime.fromisoformat(manifests[0]['captured_at']) == runner.first_audio_at
        assert runner.audio_ready.is_set()
