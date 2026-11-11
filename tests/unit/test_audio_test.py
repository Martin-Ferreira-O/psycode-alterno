from datetime import datetime, timezone
import hashlib
import io
import subprocess
from types import SimpleNamespace
from uuid import UUID
import wave

import httpx
import pytest

from psycode_agent import audio_test
from psycode_agent.config import AgentConfig


def test_windows_media_command_decodes_only_local_audio(tmp_path, monkeypatch):
    clip = tmp_path / "Una prueba de audio.MP4"
    clip.touch()
    ffmpeg = tmp_path / "FFmpeg" / "ffmpeg.exe"
    seen = []

    def decode(command, **options):
        seen.append(command)
        assert options["stdin"] == subprocess.DEVNULL
        assert options["timeout"] == 25
        assert options["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return SimpleNamespace(stdout=b"\x01\x00" * 160)

    monkeypatch.setattr(audio_test.subprocess, "run", decode)
    assert len(audio_test.decode_clip(clip, ffmpeg)) == 320
    command, = seen
    assert command[0] == str(ffmpeg)
    assert command[command.index("-i") + 1] == str(clip)
    assert command[command.index("-protocol_whitelist") + 1] == "file"
    assert command[-2:] == ["s16le", "pipe:1"]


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
