from datetime import datetime, timezone
import gzip
import hashlib
import io
from queue import Queue
import sys
from time import monotonic, sleep
from uuid import UUID
import wave

import httpx
import pytest

from psycode_agent import audio_test
from psycode_agent.config import AgentConfig


def test_bundled_clips_decompress_to_distinct_audio():
    neutral = audio_test.load_demo_audio("neutral")
    alert = audio_test.load_demo_audio("alerta")
    assert neutral != alert
    for pcm in (neutral, alert):
        assert len(pcm) >= audio_test.SAMPLE_RATE * audio_test.SAMPLE_WIDTH
        assert any(pcm)


def test_only_the_selected_clip_is_read_and_corrupt_audio_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(audio_test, "DEMO_AUDIO_DIR", tmp_path)
    pcm = b"\x01\x00" * 16000
    (tmp_path / "neutral.pcm.gz").write_bytes(gzip.compress(pcm))
    assert audio_test.load_demo_audio("neutral") == pcm
    (tmp_path / "alerta.pcm.gz").write_bytes(gzip.compress(pcm)[:-5])
    with pytest.raises(audio_test.AudioTestError, match="No se pudo abrir el audio incluido"):
        audio_test.load_demo_audio("alerta")


@pytest.mark.skipif(sys.platform != "win32", reason="Asistente Tk de Windows")
def test_audio_menu_starts_the_selected_demo_without_a_file_dialog(tmp_path, monkeypatch):
    from tkinter import filedialog, ttk

    from psycode_agent import windows_assistant

    env_file = tmp_path / "agent.env"
    selections = Queue()
    monkeypatch.setattr(windows_assistant, "read_settings",
                        lambda _: {"BOX_ID": "box-3", "PSYCODE_AGENT_TOKEN": "synthetic"})
    monkeypatch.setattr(windows_assistant, "run_audio_test",
                        lambda config, scenario, report: selections.put((config, scenario)) or "Prueba terminada")
    monkeypatch.setattr(filedialog, "askopenfilename", lambda **_: pytest.fail("Se abrió un selector de archivos"))
    window = windows_assistant.create_window(env_file)
    try:
        widgets = [window]
        for widget in widgets:
            widgets.extend(widget.winfo_children())
        button, = (widget for widget in widgets if isinstance(widget, ttk.Menubutton))
        menu = window.nametowidget(button.cget("menu"))
        for index, scenario in enumerate(audio_test.SCENARIOS):
            menu.invoke(index)
            assert selections.get(timeout=3) == (env_file, scenario)
            deadline = monotonic() + 3
            while button.instate(["disabled"]) and monotonic() < deadline:
                window.update()
                sleep(0.01)
            assert button.instate(["!disabled"])
    finally:
        window.destroy()


@pytest.mark.parametrize("samples, counts", [
    (1, [1]), (160000, [160000]), (160001, [160000, 16001]), (304000, [160000, 160000]),
])
def test_fragment_boundaries_and_wav(samples, counts):
    chunks = list(audio_test.fragments(b"\x03\x00" * samples))
    assert len(chunks) == len(counts)
    for (sequence, data, timeline), frames in zip(chunks, counts, strict=True):
        with wave.open(io.BytesIO(data), "rb") as wav:
            assert (wav.getnchannels(), wav.getframerate(), wav.getsampwidth()) == (1, 16000, 2)
            assert wav.getnframes() == frames
            assert wav.readframes(frames) == b"\x03\x00" * frames
        assert timeline["new_audio_start_sample"] == (sequence * 144000 + 16000 if sequence else 0)
        assert timeline["session_end_sample"] - timeline["session_start_sample"] == frames


def test_replays_in_order_retries_same_audio_and_reports_server_alert(monkeypatch):
    config = AgentConfig("box-3", "", 4455, "", "", 10, 1, backend_url="https://test.invalid",
                         agent_token="test.synthetic", max_retries=2, retry_backoff=0)
    test_id = UUID("5a5317b5-d9b2-49a4-9cbc-8ba661457960")
    start = datetime(2026, 11, 10, 10, tzinfo=timezone.utc)
    monkeypatch.setattr(audio_test, "uuid4", lambda: test_id)
    elapsed, posts, reports = [0], [], []
    monkeypatch.setattr(audio_test, "monotonic", lambda: elapsed[0])
    monkeypatch.setattr(audio_test, "sleep", lambda seconds: elapsed.__setitem__(0, elapsed[0] + seconds))
    samples = 304000
    chunks = list(audio_test.fragments(b"\x07\x00" * samples))
    statuses = iter([(0, 0, "receiving"), (1, 0, "receiving"), (2, 1, "analyzing"), (2, 2, "completed")])

    def server(request):
        assert request.headers["Authorization"] == "Agent test.synthetic"
        assert request.url.path.startswith(f"/api/v1/internal/audio-tests/{test_id}")
        if request.method != "POST":
            accepted, analyzed, state = next(statuses)
            return httpx.Response(200, json={"success": True, "data": {
                "test_id": str(test_id), "box": "box-3", "scenario": "alerta", "samples": samples,
                "started_at": start.isoformat(), "state": state, "accepted": accepted, "analyzed": analyzed,
                "indeterminate": 0, "expected": 2, "alerts": [{"severity": 1, "start": 1}] if analyzed else [],
            }})
        assert request.url.path.endswith("/fragments")
        sequence = 0 if len(posts) < 2 else 1
        data = chunks[sequence][1]
        checksum = hashlib.sha256(data).hexdigest()
        timestamp = start.replace(second=9 * sequence).isoformat()
        assert data in request.content and checksum.encode() in request.content and timestamp.encode() in request.content
        posts.append((sequence, elapsed[0]))
        if len(posts) == 1:
            raise httpx.ReadTimeout("Respuesta perdida", request=request)
        return httpx.Response(201, json={"success": True, "data": {
            "estado": "aceptado", "box": "box-3", "session_id": str(test_id), "secuencia": sequence,
            "formato": "wav", "checksum": checksum, "size_bytes": len(data),
        }})

    with httpx.Client(transport=httpx.MockTransport(server), headers={"Authorization": "Agent test.synthetic"}) as client:
        final = audio_test.stream_test(config, b"\x07\x00" * samples, "alerta", reports.append, client)

    assert posts == [(0, 10), (0, 10), (1, 19)]
    assert "esperando transcripción y clasificación" in reports[-1]
    assert "Prueba completada" in final and "Fragmentos analizados: 2/2" in final
    assert "Alertas de prueba: 1" in final
