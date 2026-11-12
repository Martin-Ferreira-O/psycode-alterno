from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
from queue import Queue
import sys
from threading import Event
from types import SimpleNamespace
from uuid import UUID
import wave

import httpx
import pytest

from psycode_agent import audio_test
from psycode_agent.config import AgentConfig


def test_bundled_clips_are_distinct_compressed_audio():
    neutral = audio_test.demo_audio_path("neutral").read_bytes()
    alert = audio_test.demo_audio_path("alerta").read_bytes()
    assert neutral != alert
    assert all(0 < len(data) < 600 * 16000 * 2 for data in (neutral, alert))


def test_only_the_selected_clip_is_read_and_corrupt_audio_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(audio_test, "DEMO_AUDIO_DIR", tmp_path)
    clip = tmp_path / "neutral.ogg"
    clip.write_bytes(b"OggS")
    pcm = b"\x01\x00" * (600 * 16000)

    def decode(command, **options):
        assert command[command.index("-i") + 1] == str(clip)
        assert command[command.index("-ar") + 1] == "16000"
        assert options["timeout"] == 20
        return SimpleNamespace(stdout=pcm)

    monkeypatch.setattr(audio_test.subprocess, "run", decode)
    assert audio_test.load_demo_audio("neutral", Path("ffmpeg.exe")) == pcm
    (tmp_path / "alerta.ogg").write_bytes(b"invalid")
    with pytest.raises(audio_test.AudioTestError, match="dañado"):
        audio_test.load_demo_audio("alerta", Path("ffmpeg.exe"))


@pytest.mark.skipif(sys.platform != "win32", reason="Asistente Tk de Windows")
def test_audio_menu_starts_the_selected_demo_without_a_file_dialog(tmp_path, monkeypatch):
    from tkinter import filedialog, ttk

    from psycode_agent import windows_assistant

    env_file = tmp_path / "agent.env"
    selections = Queue()
    monkeypatch.setattr(windows_assistant, "read_settings",
                        lambda _: {"BOX_ID": "box-3", "PSYCODE_AGENT_TOKEN": "synthetic"})
    monkeypatch.setattr(windows_assistant, "show_audio_player",
                        lambda parent, config, scenario: selections.put((config, scenario)))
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
            assert button.instate(["!disabled"])
    finally:
        window.destroy()


@pytest.mark.skipif(sys.platform != "win32", reason="Asistente Tk de Windows")
def test_windows_player_jumps_to_marker_and_stops(tmp_path, monkeypatch):
    import tkinter as tk
    from tkinter import ttk

    from psycode_agent import windows_demo_player

    started, stopped = Queue(), Queue()
    root = tk.Tk()
    actions = []

    def run(env_file, scenario, position, stop, report, on_playback):
        started.put(position)
        assert stop.wait(4)
        stopped.put(position)
        return "Prueba detenida"

    def exercise():
        dialog, = root.winfo_children()
        widgets = [dialog]
        for widget in widgets:
            widgets.extend(widget.winfo_children())
        buttons = {widget.cget("text"): widget for widget in widgets if isinstance(widget, ttk.Button)}
        try:
            actions.append(started.get(timeout=1))
            buttons["07:23 · Expresión de malestar e ideación"].invoke()
            dialog.after(250, lambda: finish(dialog, buttons["Parar"]))
        except Exception as exc:
            actions.append(exc)
            dialog.destroy()

    def finish(dialog, button):
        try:
            actions.extend((stopped.get(timeout=1), started.get(timeout=1)))
            button.invoke()
            actions.append(stopped.get(timeout=1))
        except Exception as exc:
            actions.append(exc)
        dialog.after(200, dialog.destroy)

    monkeypatch.setattr(windows_demo_player, "run_audio_test", run)
    try:
        root.after(100, exercise)
        windows_demo_player.show_audio_player(root, tmp_path / "agent.env", "alerta")
        assert actions == [0, 0, 443, 443]
    finally:
        root.destroy()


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


@pytest.mark.parametrize("negotiated", [False, True])
def test_stop_interrupts_wait_and_closes_the_test_without_uploading(monkeypatch, negotiated):
    config = AgentConfig("box-3", "", 4455, "", "", 10, 1, backend_url="https://test.invalid",
                         agent_token="test.synthetic")
    test_id = UUID("5a5317b5-d9b2-49a4-9cbc-8ba661457960")
    monkeypatch.setattr(audio_test, "uuid4", lambda: test_id)
    pcm = b"\x01\x00" * (16000 * 600)
    stop = Event()
    methods = []

    def server(request):
        methods.append(request.method)
        if request.method == "PUT":
            assert json.loads(request.content)["samples"] == 9600000
            stop.set()
        return httpx.Response(200, json={"success": True, "data": {
            "test_id": str(test_id), "box": "box-3", "scenario": "alerta", "samples": 9600000,
            "started_at": "2026-11-11T00:00:00Z", "state": "receiving" if request.method == "PUT" else "stopped",
            "accepted": 0, "analyzed": 0, "indeterminate": 0, "expected": 1 if negotiated else 67, "alerts": [],
            **({"fragment_profile_version": 1, "audio_chunk_duration": 600} if negotiated else {}),
        }})

    with httpx.Client(transport=httpx.MockTransport(server)) as client:
        result = audio_test.stream_test(config, pcm, "alerta", lambda _: None, client, stop=stop)

    assert methods == ["PUT", "DELETE"]
    assert result.startswith("Prueba detenida")


@pytest.mark.parametrize("version,duration,expected", [(1, 60, 11), (1, 600, 1), (2, 60, 10), (2, 600, 1)])
def test_demo_uses_server_operational_profile_and_waits_for_complete_audio(monkeypatch, version, duration, expected):
    config = AgentConfig("box-3", "", 4455, "", "", 10, 1,
                         backend_url="https://test.invalid", agent_token="test.synthetic")
    test_id = UUID("5a5317b5-d9b2-49a4-9cbc-8ba661457960")
    monkeypatch.setattr(audio_test, "uuid4", lambda: test_id)
    elapsed, uploaded, reports = [0.0], [], []
    monkeypatch.setattr(audio_test, "monotonic", lambda: elapsed[0])
    monkeypatch.setattr(audio_test, "sleep", lambda seconds: elapsed.__setitem__(0, elapsed[0] + seconds))
    def upload(self, client, wav, identity, sequence, captured_at, temporal):
        with wave.open(io.BytesIO(wav), "rb") as stream:
            assert stream.getnframes() == temporal["session_end_sample"] - temporal["session_start_sample"]
        assert temporal["chunk_samples"] == duration * 16000
        assert temporal["overlap_samples"] == (0 if version == 2 else 16000)
        assert elapsed[0] >= temporal["session_end_sample"] / 16000
        uploaded.append((sequence, elapsed[0]))
    monkeypatch.setattr(audio_test.BackendClient, "upload_test_fragment", upload)
    def server(request):
        assert request.url.params["fragment_profile_version"] == "2"
        if request.method == "PUT":
            assert json.loads(request.content) == {"scenario": "neutral", "samples": 600 * 16000}
        count = len(uploaded)
        return httpx.Response(200, json={"success": True, "data": {
            "test_id": str(test_id), "box": "box-3", "scenario": "neutral", "samples": 600 * 16000,
            "started_at": "2026-11-11T00:00:00Z", "state": "completed" if count == expected else "receiving",
            "accepted": count, "analyzed": count, "indeterminate": 0, "expected": expected, "alerts": [],
            "fragment_profile_version": version, "audio_chunk_duration": duration,
            **({"audio_chunk_overlap": 0} if version == 2 else {}),
        }})
    with httpx.Client(transport=httpx.MockTransport(server)) as client:
        result = audio_test.stream_test(config, bytes(600 * 32000), "neutral", reports.append, client)
    assert len(uploaded) == expected
    assert uploaded[0] == (0, duration)
    assert uploaded[-1][1] == 600
    assert f"Duración configurada de fragmentos: {duration} s" in result
    assert "Prueba completada" in result


@pytest.mark.parametrize("duration", [None, True, 9, 601, "600"])
def test_invalid_negotiated_profile_is_rejected_before_upload(duration):
    identity = {"test_id": "synthetic", "box": "box-3", "scenario": "neutral", "samples": 600 * 16000}
    data = {**identity, "started_at": "2026-11-11T00:00:00Z", "state": "receiving",
            "accepted": 0, "analyzed": 0, "indeterminate": 0, "expected": 1, "alerts": [],
            "fragment_profile_version": 1, "audio_chunk_duration": duration}
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"success": True, "data": data}))) as client:
        with pytest.raises(audio_test.AudioTestError, match="estado de prueba inválido"):
            audio_test._status(client, "PUT", "https://test.invalid/test", identity, None)


def test_profile_cannot_change_during_demo():
    identity = {"test_id": "synthetic", "box": "box-3", "scenario": "neutral", "samples": 30 * 16000,
                "fragment_profile_version": 1, "audio_chunk_duration": 20}
    # Both profiles produce two fragments: count alone cannot detect the change.
    data = {**identity, "audio_chunk_duration": 21, "started_at": "2026-11-11T00:00:00Z", "state": "receiving",
            "accepted": 0, "analyzed": 0, "indeterminate": 0, "expected": 2, "alerts": []}
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"success": True, "data": data}))) as client:
        with pytest.raises(audio_test.AudioTestError, match="estado de prueba inválido"):
            audio_test._status(client, "GET", "https://test.invalid/test", identity, 2)


@pytest.mark.parametrize("duration,seconds,overlap,count,last", [
    (600, 600, 0, 1, 600), (60, 600, 0, 10, 60),
    (60, 61, 0, 2, 1), (10, 600, 1, 67, 6),
])
def test_explicit_overlap_keeps_real_partial_and_legacy(duration, seconds, overlap, count, last):
    chunks = list(audio_test.fragments(bytes(seconds * 32000), duration, overlap))
    assert len(chunks) == count
    sequence, wav, temporal = chunks[-1]
    assert sequence == count - 1
    with wave.open(io.BytesIO(wav), "rb") as stream:
        assert stream.getnframes() == last * 16000
    assert temporal["session_end_sample"] == seconds * 16000
    assert temporal["session_end_sample"] > temporal["new_audio_start_sample"]


@pytest.mark.parametrize("overlap", [None, False, 1, -1, "0", 0.0])
def test_invalid_v2_overlap_is_rejected(overlap):
    identity = {"test_id": "synthetic", "box": "box-3", "scenario": "neutral", "samples": 600 * 16000}
    data = {**identity, "started_at": "2026-11-11T00:00:00Z", "state": "receiving",
            "accepted": 0, "analyzed": 0, "indeterminate": 0, "expected": 1, "alerts": [],
            "fragment_profile_version": 2, "audio_chunk_duration": 600, "audio_chunk_overlap": overlap}
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"success": True, "data": data}))) as client:
        with pytest.raises(audio_test.AudioTestError):
            audio_test._status(client, "PUT", "https://test.invalid/test", identity, None)
