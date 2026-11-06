import subprocess
import threading
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from psycode_agent import audio_chunker


class FakeStdout:
    def __init__(self, process):
        self.process = process
        self.calls = 0

    def read(self, size):
        self.calls += 1
        if self.calls == 1:
            return b"\x00\x00" * 1600
        self.process.ended.wait(5)
        return b""

    def close(self):
        pass


class FakeFFmpeg:
    def __init__(self):
        self.ended = threading.Event()
        self.stdout = FakeStdout(self)

    def poll(self):
        return -15 if self.ended.is_set() else None

    def terminate(self):
        self.ended.set()

    def kill(self):
        self.ended.set()

    def wait(self, timeout=None):
        if not self.ended.wait(timeout):
            raise subprocess.TimeoutExpired("ffmpeg", timeout)
        return -15


def test_detiene_ffmpeg_vivo_sin_progreso_pcm(tmp_path, monkeypatch):
    process = FakeFFmpeg()
    monkeypatch.setattr(audio_chunker.subprocess, "Popen", lambda *a, **kw: process)

    config = SimpleNamespace(
        box_id="box-3",
        agent_state_root=str(tmp_path),
        chunk_duration=10,
        chunk_overlap=1,
        stream_url="rtsp://synthetic",
        min_free_bytes=0,
        checkpoint_interval=0.1,
        pcm_stall_timeout=0.15,
        pcm_first_audio_timeout=0.3,
    )
    runner = SimpleNamespace(
        authorized_end=None,
        cut_at=None,
        first_audio_at=None,
        audio_ready=threading.Event(),
    )
    stop = threading.Event()

    with pytest.raises(RuntimeError, match="AGENT_PCM_STALLED"):
        audio_chunker.capture_audio(
            config=config,
            seconds=None,
            session_id=uuid4(),
            captured_at_start=datetime.now(timezone.utc),
            stop_event=stop,
            runner=runner,
        )

    assert runner.pcm_progress.snapshot()["samples_received"] == 1600
    assert runner.pcm_watchdog_fault == "AGENT_PCM_STALLED"
    assert runner.local_end_reason == "AGENT_INTERRUPTED"
    assert process.ended.is_set()
    assert stop.is_set()
