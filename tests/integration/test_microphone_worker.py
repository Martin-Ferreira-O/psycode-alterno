"""Proceso real de captura con un controlador de audio sintético."""
import io
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from psycode_agent import microphone
from psycode_agent.audio_chunker import read_pcm
from psycode_agent.command_journal import CommandJournal
from psycode_agent.domain import Command

FAKE_DRIVER = '''
import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

class CallbackAbort(Exception):
    pass

class Stream:
    def __init__(self, *, samplerate, channels, dtype, device, blocksize, callback):
        Path(os.environ["PSYCODE_TEST_MIC_CLOSED"]).with_name("opened").touch()
        assert (samplerate, channels, dtype, device, blocksize) == (16000, 1, "int16", 0, 800)
        self.callback = callback
        self.active = False
        self.thread = threading.Thread(target=self.feed, daemon=True)

    def start(self):
        self.active = True
        self.thread.start()

    def feed(self):
        fault = os.environ.get("PSYCODE_TEST_MIC_FAULT")
        while self.active:
            time.sleep(0.05)
            try:
                self.callback(b"\\x01\\x00" * 800, 800,
                    SimpleNamespace(currentTime=10, inputBufferAdcTime=9.95),
                    SimpleNamespace(input_overflow=fault == "overflow", input_underflow=fault == "underflow"))
            except CallbackAbort:
                self.active = False

    def close(self):
        Path(os.environ["PSYCODE_TEST_MIC_CLOSED"]).touch()
        if os.environ.get("PSYCODE_TEST_MIC_HANG") == "1":
            threading.Event().wait(30)
        self.active = False
        self.thread.join(1)

sys.modules["sounddevice"] = SimpleNamespace(
    query_devices=lambda: [{"index": 0, "hostapi": 0, "max_input_channels": 1, "name": "Synthetic mic"}],
    query_hostapis=lambda: [{"name": "Windows WASAPI" if sys.platform == "win32" else "Synthetic",
                            "default_input_device": 0}],
    default=SimpleNamespace(device=(0, -1)),
    WasapiSettings=lambda **kw: kw,
    RawInputStream=(lambda extra_settings=None, **kw: Stream(**kw)),
    CallbackAbort=CallbackAbort,
)
from psycode_agent import microphone

if os.environ.get("PSYCODE_TEST_PINNED_MIC") == "1":
    microphone._devices = lambda audio, *, include_endpoint_ids: [
        {"index": 1, "name": "Synthetic mic", "api": "Synthetic", "default": True,
         "endpoint_id": "other-camera"},
        {"index": 0, "name": "Renamed mic", "api": "Synthetic", "default": False,
         "endpoint_id": "room-camera"},
    ] if include_endpoint_ids else []

raise SystemExit(microphone.main())
'''


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    command = Command(uuid4(), uuid4(), "box-3", "inicio", now - timedelta(seconds=1),
                      now + timedelta(seconds=30))
    journal = CommandJournal(tmp_path, command.box)
    journal.prepare(command)
    monkeypatch.setenv("PSYCODE_TEST_MIC_CLOSED", str(tmp_path / "closed"))
    monkeypatch.setattr(microphone, "_worker_command", lambda: [sys.executable, "-c", FAKE_DRIVER])
    return command, journal


@pytest.mark.parametrize("mode", ["deadline", "stop", "blocked_driver"])
def test_capture_worker_cuts_and_releases_lock(tmp_path, monkeypatch, prepared, mode):
    command, _ = prepared
    if mode == "blocked_driver":
        monkeypatch.setenv("PSYCODE_TEST_MIC_HANG", "1")
    cfg = SimpleNamespace(box_id=command.box, audio_input="Synthetic mic")
    deadline = time.monotonic() + (2 if mode == "deadline" else 20)
    with (
        ThreadPoolExecutor(max_workers=1) as reader,
        microphone.open_worker(cfg, tmp_path, command.command_id, command.session_id, deadline) as child,
    ):
        try:
            first = reader.submit(read_pcm, child.stdout).result(timeout=5)
            assert first is not None
            # Vaciar el pipe mientras corre el proceso. En el caso de plazo,
            # stdin debe quedar abierto para que el cierre lo active el reloj.
            remaining = reader.submit(child.stdout.read)
            with pytest.raises(OSError):
                with microphone._microphone_lock(tmp_path):
                    pytest.fail("El micrófono ya está en uso")
            if mode != "deadline":
                child.stdin.close()
            assert child.wait(timeout=5) == (1 if mode == "blocked_driver" else 0)
            output = io.BytesIO(remaining.result(timeout=1))
            tick, pcm = first
            assert pcm == b"\x01\x00" * (len(pcm) // 2)
            assert tick + len(pcm) / 32000 <= deadline + 0.0001
            while packet := read_pcm(output):
                tick, pcm = packet
                assert tick + len(pcm) / 32000 <= deadline + 0.0001
        finally:
            if child.poll() is None:
                child.kill()
    assert (tmp_path / "closed").exists()
    microphone.wait_until_idle(tmp_path)


@pytest.mark.parametrize(("fault", "exit_code"), [
    ("overflow", microphone.INPUT_OVERFLOW_EXIT_CODE),
    ("underflow", microphone.INPUT_UNDERFLOW_EXIT_CODE),
])
def test_worker_reports_portaudio_input_status(tmp_path, monkeypatch, prepared, fault, exit_code):
    command, _ = prepared
    monkeypatch.setenv("PSYCODE_TEST_MIC_FAULT", fault)
    config = SimpleNamespace(box_id=command.box, audio_input="Synthetic mic")
    with microphone.open_worker(config, tmp_path, command.command_id, command.session_id,
                                time.monotonic() + 10) as child:
        assert child.wait(timeout=5) == exit_code
        assert child.stdout.read() == b""
    assert (tmp_path / "closed").exists()


def test_worker_does_not_open_without_prepared_order(tmp_path, prepared):
    command, journal = prepared
    journal.mark_executed(command, datetime.now(timezone.utc))
    cfg = SimpleNamespace(box_id=command.box)
    with microphone.open_worker(cfg, tmp_path, command.command_id, command.session_id,
                                time.monotonic() + 10) as child:
        assert child.wait(timeout=5) == 1
        assert child.stdout.read() == b""
    assert not (tmp_path / "microphone.lock").exists()


@pytest.mark.parametrize("endpoint_id", ["room-camera", "disconnected-camera"])
def test_worker_uses_pinned_endpoint_even_when_the_saved_name_matches_another_input(
        tmp_path, monkeypatch, prepared, endpoint_id):
    command, _ = prepared
    monkeypatch.setenv("PSYCODE_TEST_PINNED_MIC", "1")
    config = SimpleNamespace(box_id=command.box, audio_input="Synthetic mic", audio_input_id=endpoint_id)
    with microphone.open_worker(config, tmp_path, command.command_id, command.session_id,
                                time.monotonic() + 5) as child:
        if endpoint_id == "room-camera":
            assert read_pcm(child.stdout)
            assert microphone.close_worker(child) == 0
        else:
            assert child.wait(timeout=5) == 1
            assert child.stdout.read() == b""
    assert (tmp_path / "opened").exists() == (endpoint_id == "room-camera")
    assert (tmp_path / "closed").exists() == (endpoint_id == "room-camera")


def test_worker_closes_when_its_parent_crashes(tmp_path, prepared):
    command, _ = prepared
    parent = '''
import os, sys, time
from types import SimpleNamespace
from psycode_agent import microphone
from psycode_agent.audio_chunker import read_pcm

root, cid, sid, driver = sys.argv[1:]
microphone._worker_command = lambda: [sys.executable, "-c", driver]
worker = microphone.open_worker(SimpleNamespace(box_id="box-3"), root, cid, sid, time.monotonic() + 20)
assert read_pcm(worker.stdout)
os._exit(0)
'''
    subprocess.run([sys.executable, "-c", parent, str(tmp_path), str(command.command_id),
                    str(command.session_id), FAKE_DRIVER], timeout=5, check=True)
    microphone.wait_until_idle(tmp_path)
    assert (tmp_path / "closed").exists()


def test_unavailable_input_replays_identical_failure_without_authorizing_uploads(tmp_path, prepared):
    from psycode_agent.config import AgentConfig
    from psycode_agent.control import WebSocketControl
    from psycode_agent.session_coordinator import SessionCoordinator

    command, journal = prepared
    # Una orden nueva debe llegar a preparar e intentar abrir el dispositivo.
    command = Command(uuid4(), uuid4(), command.box, "inicio", command.scheduled_start, command.scheduled_end)
    config = AgentConfig(command.box, 10, 1, audio_input="Missing mic", agent_state_root=str(tmp_path),
                         backend_url="https://synthetic.example", agent_token="synthetic")
    sent = []

    def lose_receipt(kind, data, receipt):
        sent.append(data)
        raise TimeoutError("synthetic lost receipt")

    control = WebSocketControl(config)
    control._request = lose_receipt
    coordinator = SessionCoordinator(config, control, journal=journal)
    with pytest.raises(TimeoutError):
        coordinator.handle_command(command)
    assert sent[0]["success"] is False
    assert sent[0]["error_code"] == "AGENT_START_FAILED"
    assert not journal.start_confirmed(command.session_id)

    def recover_receipt(kind, data, receipt):
        sent.append(data)
        return {"command_id": data["command_id"], "session": {"session_id": data["session_id"]}}

    control = WebSocketControl(config)
    control._request = recover_receipt
    restarted = SessionCoordinator(config, control, journal=journal)
    restarted.reconcile_startup(journal.unresolved_sessions())
    control.replay_acknowledgements()
    restarted.retry_pending_confirmation()
    restarted.handle_command(command)
    assert sent == [sent[0], sent[0]]
    assert journal.get(command.command_id)["state"] == "acknowledged"
    assert not journal.start_confirmed(command.session_id)


def test_worker_pcm_becomes_a_wav_with_the_authorized_profile(tmp_path, prepared, monkeypatch):
    import wave
    from unittest.mock import Mock

    from psycode_agent.config import AgentConfig
    from psycode_agent.fragment_store import FragmentStore
    from psycode_agent.session_coordinator import SessionCoordinator

    template, journal = prepared
    start = Command(uuid4(), uuid4(), template.box, "inicio", template.scheduled_start,
                    template.scheduled_end, audio_chunk_duration=10, audio_chunk_overlap=0)
    config = AgentConfig(start.box, 60, 1, audio_input="Synthetic mic",
                         backend_url="https://synthetic.example", agent_token="synthetic",
                         agent_state_root=str(tmp_path))
    uploader = Mock()
    monkeypatch.setattr("psycode_agent.capture_runner.UploadWorker", lambda queue: uploader)
    control = Mock()
    coordinator = SessionCoordinator(config, control, journal=journal)
    try:
        assert coordinator.handle_command(start) == start.session_id
        assert journal.start_confirmed(start.session_id)
        assert (coordinator.runner.audio_ready.is_set()
                and coordinator.runner.authorization_confirmed.is_set())
        end = datetime.now(timezone.utc)
        stop = Command(uuid4(), start.session_id, start.box, "detencion", start.scheduled_start, end)
        coordinator.request_stop(stop)
        assert coordinator.handle_command(stop) == 0
    finally:
        coordinator.shutdown_after_control_failure()

    pending, = FragmentStore(tmp_path / "fragments").pending()
    metadata = pending["metadata"]
    assert metadata["session_id"] == str(start.session_id)
    assert metadata["temporal"]["overlap_samples"] == 0
    with wave.open(str(pending["audio_path"]), "rb") as wav:
        assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (16000, 1, 2)
        assert wav.getnframes() == metadata["temporal"]["session_end_sample"] > 0
        assert wav.readframes(wav.getnframes()) == b"\x01\x00" * wav.getnframes()
    assert control.acknowledge.call_args.kwargs["last_sequence"] == 0
    assert (tmp_path / "closed").exists()


def test_windows_lists_capture_endpoints_and_selects_shared_wasapi(monkeypatch):
    monkeypatch.setattr(microphone.sys, "platform", "win32")
    monkeypatch.setattr(microphone, "_wasapi_endpoint_id", lambda audio, index: f"endpoint-{index}")
    audio = SimpleNamespace(
        query_hostapis=lambda: [
            {"name": "MME", "default_input_device": 0},
            {"name": "Windows WASAPI", "default_input_device": 1},
        ],
        query_devices=lambda: [
            {"index": 0, "hostapi": 0, "name": "Micrófono", "max_input_channels": 1},
            {"index": 1, "hostapi": 1, "name": "Micrófono", "max_input_channels": 2},
            {"index": 2, "hostapi": 1, "name": "Altavoces", "max_input_channels": 0},
            {"index": 3, "hostapi": 1, "name": "Altavoces [Loopback]", "max_input_channels": 2},
            {"index": 4, "hostapi": 1, "name": "Micrófono USB", "max_input_channels": 1},
        ],
        WasapiSettings=lambda **settings: settings,
    )
    devices = list(microphone._devices(audio, include_endpoint_ids=True))
    assert [item["index"] for item in devices] == [1, 4]
    assert microphone._select_input(devices, "")["index"] == 1
    settings = microphone._input_settings(audio, microphone._select_input(devices, "Micrófono USB"))
    assert settings == {"device": 4, "samplerate": 16000, "channels": 1, "dtype": "int16",
                        "extra_settings": {"auto_convert": True}}
    with pytest.raises(RuntimeError, match="MICROPHONE_NOT_FOUND"):
        microphone._select_input(devices, "Micrófono desconectado")
    assert microphone._select_input(devices, "Micrófono", "endpoint-4")["index"] == 4
