from datetime import datetime, timedelta, timezone
from io import BytesIO
import os
from threading import Event
from time import monotonic
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4
import wave

import pytest

from psycode_agent import audio_chunker, local_recordings
from psycode_agent.filesystem import _windows_move_path
from psycode_agent.microphone import BLOCK_FRAMES, PCM_HEADER, SAMPLE_RATE, SAMPLE_WIDTH


@pytest.mark.parametrize(("overlap", "archive", "seconds"), [
    (0, "saved", 21), (1, "saved", 21), (1, "saved", 3), (1, "disk_low", 21), (1, None, 21),
])
def test_copy_uses_the_same_pcm_as_published_fragments(tmp_path, monkeypatch, overlap, archive, seconds):
    root = tmp_path / "state"
    target = tmp_path / "Grabaciones de sesión"
    target.mkdir()
    local_recordings.select_recording_folder(root, target)
    folder = local_recordings.local_recording_folder(root)
    assert folder == target / "Psycode Audio"
    if archive is None:
        local_recordings.select_recording_folder(root, None)
    if archive == "disk_low":
        disk_usage = local_recordings.shutil.disk_usage
        monkeypatch.setattr(local_recordings.shutil, "disk_usage",
                            lambda path: SimpleNamespace(free=0) if path == folder else disk_usage(path))

    blocks = [index.to_bytes(2, "little") * BLOCK_FRAMES for index in range(seconds * SAMPLE_RATE // BLOCK_FRAMES)]
    pcm = b"".join(blocks)
    tick = monotonic()
    packet_stream = BytesIO(b"".join(
        PCM_HEADER.pack(tick + index * BLOCK_FRAMES / SAMPLE_RATE, len(block)) + block
        for index, block in enumerate(blocks)
    ))
    microphone = Mock(return_value=SimpleNamespace(stdout=packet_stream))
    monkeypatch.setattr(audio_chunker, "open_worker", microphone)
    monkeypatch.setattr(audio_chunker, "close_worker", lambda _: 0)
    config = SimpleNamespace(box_id="box-3", agent_state_root=str(root), chunk_duration=10,
                             chunk_overlap=overlap, audio_v2=not overlap)
    notify = Mock()
    session = uuid4()
    started = datetime(2026, 11, 16, 22, 59, 59, tzinfo=timezone.utc)
    runner = SimpleNamespace(capture_started_tick=tick - 2, authorized_end=None, cut_at=None, audio_ready=Event())
    output = audio_chunker.capture_audio(config, seconds, session, started, on_fragment_saved=notify, runner=runner)
    microphone.assert_called_once()
    sequences = [0] if seconds == 3 else [0, 1, 2]
    assert [call.args[0]["sequence"] for call in notify.call_args_list] == sequences
    for sequence in sequences:
        start = sequence * (10 - overlap) * SAMPLE_RATE * SAMPLE_WIDTH
        with wave.open(str(output / f"{sequence:06d}.wav"), "rb") as wav:
            assert wav.readframes(wav.getnframes()) == pcm[start:start + 10 * SAMPLE_RATE * SAMPLE_WIDTH]

    assert local_recordings.local_recording_result(root) == archive
    assert not list(folder.glob("*.part"))
    if archive == "saved":
        first_audio = started + timedelta(seconds=2)
        assert runner.first_audio_at == first_audio
        stamp = first_audio.astimezone().strftime("%Y-%m-%d_%H-%M-%S")
        recording = folder / f"{stamp}_{session}.wav"
        assert list(folder.glob("*.wav")) == [recording]
        path = _windows_move_path(recording) if os.name == "nt" else str(recording)
        with wave.open(path, "rb") as wav:
            assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, 16000)
            assert wav.readframes(wav.getnframes()) == pcm
    else:
        assert not list(folder.glob("*.wav"))


@pytest.mark.skipif(os.name != "nt", reason="Límite de nombres de la API Win32")
def test_dated_recording_is_finalized_when_full_path_exceeds_max_path(tmp_path):
    root = tmp_path / "state"
    target = tmp_path / ("a" * max(1, 209 - len(str(tmp_path))))
    target.mkdir()
    local_recordings.select_recording_folder(root, target)
    session = uuid4()
    recording = local_recordings.session_recording(root, session, min_free_bytes=0)
    recording.append(b"\x01\x00", 0, datetime(2026, 11, 16, tzinfo=timezone.utc))
    recording.finish()
    assert local_recordings.local_recording_result(root) == "saved"
    folder = local_recordings.local_recording_folder(root)
    output, = folder.glob("*.wav")
    assert len(str(output)) >= 260
    with wave.open(_windows_move_path(output), "rb") as wav:
        assert wav.readframes(1) == b"\x01\x00"
