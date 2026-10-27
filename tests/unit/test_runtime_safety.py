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


def test_revocation_keeps_only_authorized_partial_with_new_audio():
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
        now=datetime.now(timezone.utc)
        runner=SimpleNamespace(authorized_end=now+timedelta(seconds=60),cut_at=now+timedelta(seconds=2.5),
                               audio_ready=threading.Event(),first_audio_at=None)
        sid=uuid4()
        with patch('psycode_agent.audio_chunker.subprocess.Popen',return_value=Process()):
            output=capture_audio(cfg,12,sid,now,runner=runner)
        manifests=[json.loads(p.read_text()) for p in output.glob('*.json')]
        assert len(manifests)==1
        assert 38000<manifests[0]['temporal']['session_end_sample']<=40000
        assert manifests[0]['temporal']['new_audio_start_sample']==0
        assert runner.audio_ready.is_set()
