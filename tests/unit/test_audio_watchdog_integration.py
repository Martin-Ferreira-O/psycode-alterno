import subprocess
import threading
import time
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import Mock

import pytest

from psycode_agent import audio_chunker
from psycode_agent.microphone import PCM_HEADER, BLOCK_FRAMES


class FakeStdout:
    def __init__(self, process):
        self.process = process
        self.calls = 0
        self.first_tick = time.monotonic()

    def read(self, size):
        self.calls += 1
        if self.calls in (1, 3):
            tick = self.first_tick + (self.calls - 1) * 0.025
            return PCM_HEADER.pack(tick, BLOCK_FRAMES * 2)
        if self.calls in (2, 4):
            return b"\x00" * size
        self.process.watchdog_time = 1
        self.process.ended.wait(5)
        return b""

    def close(self):
        pass


class FakeWorker:
    def __init__(self):
        self.ended = threading.Event()
        self.watchdog_time = 0
        self.stdout = FakeStdout(self)
        self.stdin = Mock()
        self.stdin.close.side_effect = self.terminate

    def poll(self):
        return -15 if self.ended.is_set() else None

    def terminate(self):
        self.ended.set()

    def kill(self):
        self.ended.set()

    def wait(self, timeout=None):
        if not self.ended.wait(timeout):
            raise subprocess.TimeoutExpired("microfono", timeout)
        return -15


def test_detiene_microfono_vivo_sin_progreso_pcm(tmp_path, monkeypatch):
    process = FakeWorker()
    monkeypatch.setattr(audio_chunker, "open_worker", lambda *a, **kw: process)
    monitor = audio_chunker.PCMProgressMonitor
    monkeypatch.setattr(audio_chunker, "PCMProgressMonitor",
                        lambda **kwargs: monitor(clock=lambda: process.watchdog_time, **kwargs))

    config = SimpleNamespace(
        box_id="box-3",
        agent_state_root=str(tmp_path),
        chunk_duration=10,
        chunk_overlap=1,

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

    with pytest.raises(audio_chunker.MicrophoneCaptureError, match="AGENT_PCM_STALLED"):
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
    assert process.ended.is_set()
    assert stop.is_set()
