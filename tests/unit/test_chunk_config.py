"""Configuración operativa local; no requiere OBS ni proveedores."""
import pytest

from psycode_agent.config import AgentConfig


def config(**values):
    return AgentConfig.from_values({
        "BOX_ID": "box-3", "OBSW_PASSWORD": "synthetic-password", **values,
    })


def test_default_is_sixty_seconds():
    assert config().chunk_duration == 60
    assert config().chunk_overlap == 1


@pytest.mark.parametrize("duration", [10, 60, 600, 3600])
def test_explicit_duration_is_preserved(duration):
    assert config(CHUNK_DURATION=str(duration)).chunk_duration == duration


@pytest.mark.parametrize("duration", ["-1", "0", "9"])
def test_reject_duration_below_ten_seconds(duration):
    with pytest.raises(ValueError, match="al menos 10 segundos"):
        config(CHUNK_DURATION=duration)


def test_overlap_must_be_shorter_than_fragment():
    with pytest.raises(ValueError, match="CHUNK_OVERLAP"):
        config(CHUNK_DURATION="10", CHUNK_OVERLAP="10")


def test_negotiated_duration_and_legacy_command(tmp_path):
    from dataclasses import replace
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4
    from psycode_agent.control import WebSocketControl, ControlRejected

    cfg = replace(config(), agent_state_root=str(tmp_path))
    control = WebSocketControl(cfg)
    now = datetime.now(timezone.utc)
    payload = dict(command_id=str(uuid4()), session_id=str(uuid4()), box=cfg.box_id,
                   kind="inicio", scheduled_start=now.isoformat(),
                   scheduled_end=(now + timedelta(hours=1)).isoformat())
    control._put_command(payload)
    assert next(iter(control._commands.values())).audio_chunk_duration is None
    with pytest.raises(ControlRejected):
        control._put_command({**payload, "audio_chunk_duration": 600})
    control.ready = {"capabilities": ["audio.chunk-config.v1"]}
    for invalid in (None, True, 9, 10.5, "60", 3601):
        with pytest.raises(ControlRejected):
            control._put_command({**payload, "audio_chunk_duration": invalid})
    control._put_command({**payload, "audio_chunk_duration": 600})
    assert next(iter(control._commands.values())).audio_chunk_duration == 600


def test_journal_keeps_duration_and_rejects_changed_retry(tmp_path):
    from dataclasses import replace
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4
    from psycode_agent.command_journal import CommandJournal
    from psycode_agent.domain import Command

    now = datetime.now(timezone.utc)
    command = Command(uuid4(), uuid4(), "box-3", "inicio", now,
                      now + timedelta(hours=1), 600)
    journal = CommandJournal(tmp_path, "box-3")
    journal.prepare(command)
    assert CommandJournal(tmp_path, "box-3").get(command.command_id)["audio_chunk_duration"] == 600
    with pytest.raises(ValueError):
        journal.prepare(replace(command, audio_chunk_duration=60))


@pytest.mark.parametrize("overlap", [None, 0])
def test_central_duration_is_session_local(tmp_path, overlap):
    import threading
    from dataclasses import replace
    from datetime import datetime, timedelta, timezone
    from unittest.mock import Mock
    from uuid import uuid4
    from psycode_agent.domain import Command
    from psycode_agent.session_coordinator import SessionCoordinator

    cfg = replace(config(), agent_state_root=str(tmp_path), autonomous=False)
    captured = []
    done = threading.Event()
    runner = Mock()
    runner.run.side_effect = lambda *args: done.wait(2)
    runner.stop.side_effect = done.set
    def factory(session_config):
        captured.append(session_config)
        return runner
    coordinator = SessionCoordinator(cfg, Mock(), runner_factory=factory)
    now = datetime.now(timezone.utc)
    command = Command(uuid4(), uuid4(), cfg.box_id, "inicio", now - timedelta(seconds=1),
                      now + timedelta(hours=1), 600, overlap)
    try:
        coordinator.handle_command(command)
        assert captured[0].chunk_duration == 600
        assert captured[0].chunk_overlap == (1 if overlap is None else overlap)
        assert cfg.chunk_duration == 60
        assert cfg.chunk_overlap == 1
    finally:
        done.set()
        coordinator.shutdown_after_control_failure()


@pytest.mark.parametrize("duration,total,overlap,expected", [
    (60, 61, 1, [60, 2]), (600, 601, 1, [600, 2]), (60, 60, 1, [60]),
    (600, 3600, 0, [600] * 6), (600, 600, 0, [600]), (60, 600, 0, [60] * 10),
    (60, 61, 0, [60, 1]), (600, 601, 0, [600, 1]),
])
def test_long_fragments_keep_new_partial_without_overlap_only_tail(tmp_path, duration, total, overlap, expected):
    import io
    import time
    from dataclasses import replace
    from datetime import datetime, timezone
    from unittest.mock import Mock, patch
    from uuid import uuid4
    from psycode_agent.audio_chunker import capture_audio

    cfg = replace(config(), agent_state_root=str(tmp_path), chunk_duration=duration, chunk_overlap=overlap, audio_v2=True, autonomous=False)
    process = Mock(stdout=io.BytesIO(bytes(32000 * total)))
    process.poll.return_value = 0
    process.wait.return_value = 0
    fragments = []
    def save(**kwargs):
        temporal = kwargs["temporal"]
        start = kwargs["sequence"] * (duration - overlap) * 16000
        assert temporal["session_start_sample"] == start
        assert temporal["new_audio_start_sample"] == start + (overlap * 16000 if kwargs["sequence"] else 0)
        assert temporal["session_end_sample"] == start + len(kwargs["audio"]) // 2
        fragments.append((kwargs["sequence"], len(kwargs["audio"]) / 32000))
        return {}
    with (patch("psycode_agent.audio_chunker.open_worker", return_value=process),
          patch("psycode_agent.audio_chunker.read_pcm",
                side_effect=lambda stream: (time.monotonic(), pcm) if (pcm := stream.read(32000)) else None),
          patch("psycode_agent.audio_chunker.save_fragment", side_effect=save),
          patch("psycode_agent.recovery.CaptureCheckpoint")):
        capture_audio(cfg, total, uuid4(), datetime.now(timezone.utc))
    assert fragments == list(enumerate(expected))


def test_v2_overlap_requires_explicit_capability_and_duration(tmp_path):
    from dataclasses import replace
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4
    from psycode_agent.control import WebSocketControl, ControlRejected
    control = WebSocketControl(replace(config(), agent_state_root=str(tmp_path)))
    now = datetime.now(timezone.utc)
    payload = dict(command_id=str(uuid4()), session_id=str(uuid4()), box="box-3", kind="inicio",
                   scheduled_start=now.isoformat(), scheduled_end=(now + timedelta(hours=1)).isoformat(),
                   audio_chunk_duration=600, audio_chunk_overlap=0)
    for caps in ([], ["audio.chunk-config.v1"]):
        control.ready = {"capabilities": caps}
        with pytest.raises(ControlRejected):
            control._put_command(payload)
    control.ready = {"capabilities": ["audio.chunk-config.v1", "audio.chunk-config.v2"]}
    for bad in (None, False, True, 1, -1, "0", 0.0):
        with pytest.raises(ControlRejected):
            control._put_command({**payload, "audio_chunk_overlap": bad})
    for bad in ({k: v for k, v in payload.items() if k != "audio_chunk_duration"},
                {**payload, "kind": "detencion"}):
        with pytest.raises(ControlRejected):
            control._put_command(bad)
    control._put_command(payload)
    assert next(iter(control._commands.values())).audio_chunk_overlap == 0


def test_journal_recovery_preserves_v2_and_rejects_changed_overlap(tmp_path):
    from dataclasses import replace
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4
    from psycode_agent.command_journal import CommandJournal
    from psycode_agent.domain import Command
    now = datetime.now(timezone.utc)
    command = Command(uuid4(), uuid4(), "box-3", "inicio", now, now + timedelta(hours=1), 600, 0)
    journal = CommandJournal(tmp_path, "box-3")
    journal.prepare(command)
    journal.mark_executed(command, now)
    recovered = CommandJournal(tmp_path, "box-3")
    recovered.recover()
    assert recovered.get(command.command_id)["audio_chunk_overlap"] == 0
    with pytest.raises(ValueError):
        recovered.prepare(replace(command, audio_chunk_overlap=None))
    with pytest.raises(ValueError):
        recovered.prepare(replace(command, audio_chunk_overlap=1))
