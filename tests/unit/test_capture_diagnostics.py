import threading

from psycode_agent.capture_runner import CaptureRunner
from psycode_agent.pcm_progress import PCMProgressMonitor


def make_runner():
    runner = CaptureRunner.__new__(CaptureRunner)
    runner.audio_ready = threading.Event()
    runner.capture_finished = threading.Event()
    runner.stop_event = threading.Event()
    runner.authorization_confirmed = threading.Event()
    return runner


def test_diagnostico_captura_activa():
    now = [0.0]
    runner = make_runner()
    runner.pcm_progress = PCMProgressMonitor(5, clock=lambda: now[0])
    runner.audio_ready.set()
    runner.pcm_progress.observe_pcm(b"\x00\x00" * 16000)
    runner.pcm_progress.observe_fragment(0)

    result = runner.diagnostics()

    assert result["capture_state"] == "active"
    assert not result["authorization_confirmed"]
    assert result["pcm_progress"]["state"] == "DIGITAL_SILENCE"
    assert result["pcm_progress"]["samples_received"] == 16000
    assert result["pcm_progress"]["last_fragment_sequence"] == 0
    runner.authorization_confirmed.set()
    assert runner.diagnostics()["authorization_confirmed"]


def test_diagnostico_detecta_estancamiento_y_parada():
    now = [0.0]
    runner = make_runner()
    runner.pcm_progress = PCMProgressMonitor(5, clock=lambda: now[0])
    runner.audio_ready.set()
    runner.pcm_progress.observe_pcm(b"\x01\x00" * 16000)

    now[0] = 6.0
    assert runner.diagnostics()["pcm_progress"]["stalled"]

    runner.stop_event.set()
    assert runner.diagnostics()["capture_state"] == "stop_requested"

    runner.capture_finished.set()
    assert runner.diagnostics()["capture_state"] == "finished"
