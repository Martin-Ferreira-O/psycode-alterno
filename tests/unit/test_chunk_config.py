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
    assert control.commands(cfg.box_id)[0].audio_chunk_duration is None
    with pytest.raises(ControlRejected):
        control._put_command({**payload, "audio_chunk_duration": 600})
    control.ready = {"capabilities": ["audio.chunk-config.v1"]}
    for invalid in (None, True, 9, 10.5, "60", 3601):
        with pytest.raises(ControlRejected):
            control._put_command({**payload, "audio_chunk_duration": invalid})
    control._put_command({**payload, "audio_chunk_duration": 600})
    assert control.commands(cfg.box_id)[0].audio_chunk_duration == 600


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


def test_central_duration_is_session_local(tmp_path):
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
    coordinator = SessionCoordinator(cfg, Mock(), controller=Mock(), runner_factory=factory)
    now = datetime.now(timezone.utc)
    command = Command(uuid4(), uuid4(), cfg.box_id, "inicio", now - timedelta(seconds=1),
                      now + timedelta(hours=1), 600)
    try:
        coordinator.handle_command(command)
        assert captured[0].chunk_duration == 600
        assert cfg.chunk_duration == 60
    finally:
        done.set()
        coordinator.shutdown_after_control_failure()


@pytest.mark.parametrize("duration,total,expected", [(60, 61, [60, 2]), (600, 601, [600, 2]), (60, 60, [60])])
def test_long_fragments_keep_new_partial_without_overlap_only_tail(tmp_path, duration, total, expected):
    import io
    from dataclasses import replace
    from datetime import datetime, timezone
    from unittest.mock import Mock, patch
    from uuid import uuid4
    from psycode_agent.audio_chunker import capture_audio

    cfg = replace(config(), agent_state_root=str(tmp_path), chunk_duration=duration, autonomous=False)
    process = Mock(stdout=io.BytesIO(bytes(32000 * total)))
    process.poll.return_value = 0
    process.wait.return_value = 0
    fragments = []
    def save(**kwargs):
        fragments.append((kwargs["sequence"], len(kwargs["audio"]) / 32000))
        return {}
    with (patch("psycode_agent.audio_chunker.subprocess.Popen", return_value=process),
          patch("psycode_agent.audio_chunker.save_fragment", side_effect=save),
          patch("psycode_agent.recovery.CaptureCheckpoint")):
        capture_audio(cfg, total, uuid4(), datetime.now(timezone.utc))
    assert fragments == list(enumerate(expected))
