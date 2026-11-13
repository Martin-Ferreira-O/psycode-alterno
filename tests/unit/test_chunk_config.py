"""Configuración operativa local; no requiere OBS ni proveedores."""
import pytest

from psycode_agent.config import AgentConfig


def test_individual_remote_configuration_cannot_override_global_audio(tmp_path):
    from dataclasses import replace
    from uuid import uuid4
    from psycode_agent.config import stage_configuration,apply_configuration,configuration_journal
    cfg=replace(config(),agent_state_root=str(tmp_path),agent_token='synthetic')
    stage_configuration(cfg,dict(config_id=str(uuid4()),version=1,base_local_revision=0,
        desired_config={'audio_chunk_duration':30,'audio_chunk_overlap':0}))
    result=apply_configuration(cfg,lambda updated:None)
    assert result.chunk_duration==cfg.chunk_duration and result.chunk_overlap==cfg.chunk_overlap
    with configuration_journal(cfg) as state:
        assert state['ack']['success'] is False


def test_remote_settings_wait_for_capture_and_survive_restart(tmp_path):
    from dataclasses import replace
    from uuid import uuid4
    from psycode_agent.config import stage_configuration, apply_configuration, restore_configuration, configuration_journal
    cfg = replace(config(), agent_token="synthetic-id." + "x" * 43, backend_url="https://qa.example.test",
                  agent_state_root=str(tmp_path))
    message = dict(config_id=str(uuid4()), version=1, base_local_revision=0,
                   desired_config={'heartbeat_interval': 15})
    stage_configuration(cfg, message)
    applied = []
    assert apply_configuration(cfg, applied.append, capturing=True) == cfg
    assert not applied
    changed = apply_configuration(cfg, applied.append)
    assert changed.heartbeat_interval == 15 and changed.chunk_duration == 60 and changed.chunk_overlap == 1
    assert len(applied) == 1
    assert restore_configuration(cfg).heartbeat_interval == 15
    stage_configuration(changed, message)
    apply_configuration(changed, applied.append)
    assert len(applied) == 1
    with configuration_journal(changed) as state:
        assert state["ack"]["success"] is True
        assert state["ack"]["config_id"] == message["config_id"]


def test_remote_crash_rolls_back_without_reapplying_or_restoring_credential(tmp_path):
    from dataclasses import replace
    from uuid import uuid4
    from psycode_agent.config import stage_configuration, apply_configuration, restore_configuration, configuration_journal
    cfg = replace(config(), agent_token="stable-id." + "a" * 43, backend_url="https://qa.example.test", agent_state_root=str(tmp_path))
    stage_configuration(cfg, dict(config_id=str(uuid4()), version=1, base_local_revision=0,
        desired_config={'heartbeat_interval': 15}))
    calls = []
    def crash(updated):
        calls.append(updated)
        raise SystemExit()
    with pytest.raises(SystemExit): apply_configuration(cfg, crash)
    rotated = replace(cfg, agent_token="stable-id." + "b" * 43)
    restored = restore_configuration(rotated)
    assert restored.heartbeat_interval == 30 and restored.agent_token == rotated.agent_token
    with configuration_journal(rotated) as state:
        assert state["ack"]["error_code"] == "CONFIG_RECOVERY_FAILED"
        assert state["candidate"] is None
    assert len(calls) == 1
    from psycode_agent.config import configuration_path
    assert "a" * 43 not in configuration_path(rotated).read_text()


def test_command_recovery_does_not_quarantine_configuration_ack(tmp_path):
    from dataclasses import replace
    from uuid import uuid4
    from psycode_agent.command_journal import CommandJournal
    from psycode_agent.config import stage_configuration, apply_configuration, configuration_journal, restore_configuration
    cfg = replace(config(), agent_token="synthetic." + "x" * 43, agent_state_root=str(tmp_path))
    cid = str(uuid4())
    stage_configuration(cfg, dict(config_id=cid, version=1, base_local_revision=0,
        desired_config={'heartbeat_interval': 15}))
    changed = apply_configuration(cfg, lambda updated: None)
    CommandJournal(tmp_path, cfg.box_id).recover()
    assert restore_configuration(cfg).heartbeat_interval == 15
    with configuration_journal(changed) as state:
        assert state["ack"]["config_id"] == cid
        assert state["ack"]["success"] is True
    assert not (tmp_path / cfg.box_id / "quarantine").exists()


def test_offline_local_revision_rejects_stale_web_request(tmp_path):
    from dataclasses import replace
    from uuid import uuid4
    from psycode_agent.config import note_local_configuration, stage_configuration, apply_configuration, configuration_journal
    cfg = replace(config(), agent_token="pc-a." + "x" * 43, backend_url="https://qa.example.test", agent_state_root=str(tmp_path))
    note_local_configuration(cfg, force=True)
    stage_configuration(cfg, dict(config_id=str(uuid4()), version=1, base_local_revision=0,
        desired_config={'heartbeat_interval': 15}))
    calls = []
    assert apply_configuration(cfg, calls.append) == cfg
    assert not calls
    with configuration_journal(cfg) as state:
        assert state["ack"]["error_code"] == "CONFIG_VERSION_CONFLICT"
        assert state["local_revision"] == 1
    with configuration_journal(replace(cfg, agent_token="pc-b." + "x" * 43)) as other:
        assert other["local_revision"] == 0 and other["ack"] is None


@pytest.mark.parametrize('desired', [{'audio_chunk_duration': -1}, {'audio_chunk_mode': []},
    {'audio_chunk_duration': 10, 'audio_chunk_overlap': 20}, {'obs_host': 'ignored'},
    {'heartbeat_interval': True}, {'agent_token': 'SYNTHETIC'}, [], None])
def test_invalid_remote_settings_report_failure_and_keep_last_valid(tmp_path, desired):
    from dataclasses import replace
    from uuid import uuid4
    from psycode_agent.config import stage_configuration, apply_configuration, configuration_journal
    cfg = replace(config(), agent_token="synthetic." + "x" * 43, agent_state_root=str(tmp_path))
    stage_configuration(cfg, dict(config_id=str(uuid4()), version=1, base_local_revision=0, desired_config=desired))
    calls = []
    apply_configuration(cfg, calls.append)
    assert calls[-1].chunk_duration == 60
    with configuration_journal(cfg) as state:
        assert state["ack"]["success"] is False
        assert state["effective"] == {"heartbeat_interval":30}


def test_remote_configuration_preserves_existing_fractional_heartbeat(tmp_path):
    from dataclasses import replace
    from uuid import uuid4
    from psycode_agent.config import configuration_journal, stage_configuration, apply_configuration, restore_configuration
    cfg = replace(config(HEARTBEAT_INTERVAL="0.5",CHUNK_DURATION="7200"),
        agent_state_root=str(tmp_path),agent_token="synthetic."+"x"*43)
    with configuration_journal(cfg) as state:
        assert state["effective"]["heartbeat_interval"] == .5
    stage_configuration(cfg,dict(config_id=str(uuid4()),version=1,base_local_revision=0,
        desired_config={}))
    changed=apply_configuration(cfg,lambda updated:None)
    assert changed.heartbeat_interval == .5 and changed.chunk_duration == 7200
    assert restore_configuration(cfg).heartbeat_interval == .5


def test_local_file_edit_is_detected_without_resetting_unchanged_remote_values(tmp_path):
    from dataclasses import replace
    from uuid import uuid4
    from psycode_agent.config import stage_configuration, apply_configuration, restore_configuration, note_local_configuration, configuration_journal
    cfg=replace(config(),agent_state_root=str(tmp_path),agent_token="synthetic."+"x"*43)
    stage_configuration(cfg,dict(config_id=str(uuid4()),version=1,base_local_revision=0,
        desired_config={'heartbeat_interval': 15}))
    apply_configuration(cfg,lambda updated:None)
    # Saving an unrelated preference (microphone, Smile) must preserve the
    # remotely applied profile rather than restore defaults from the file.
    note_local_configuration(cfg,force=True)
    restored=restore_configuration(cfg)
    assert restored.heartbeat_interval==15 and restored.chunk_duration==60 and restored.chunk_overlap==1
    edited=restore_configuration(replace(cfg,heartbeat_interval=20,chunk_duration=600))
    assert edited.chunk_duration==600 and edited.heartbeat_interval==20
    with configuration_journal(edited) as state:
        assert state["local_revision"]==2
        assert state["effective"]=={'heartbeat_interval':20}


def test_application_error_restores_last_valid_and_persists_failed_ack(tmp_path):
    from dataclasses import replace
    from uuid import uuid4
    from psycode_agent.config import stage_configuration,apply_configuration,configuration_journal
    cfg=replace(config(),agent_state_root=str(tmp_path),agent_token='synthetic')
    stage_configuration(cfg,dict(config_id=str(uuid4()),version=1,base_local_revision=0,
        desired_config={'heartbeat_interval': 15}))
    attempts=[]
    def install(updated):
        attempts.append(updated.heartbeat_interval)
        if len(attempts)==1:raise OSError('synthetic application error')
    assert apply_configuration(cfg,install)==cfg
    assert attempts==[15,30]
    with configuration_journal(cfg) as state:
        assert state['ack']['error_code']=='CONFIG_APPLY_FAILED'
        assert state['ack']['success'] is False and state['phase']=='stable'
        assert state['effective']=={'heartbeat_interval':30}


def test_legacy_configuration_journal_does_not_restore_audio_or_create_control_conflict(tmp_path):
    from dataclasses import replace
    from uuid import uuid4
    from psycode_agent.config import configuration_journal, configuration_path, restore_configuration
    from psycode_agent.filesystem import atomic_write_json
    cfg = replace(config(), agent_state_root=str(tmp_path), agent_token="synthetic." + "x" * 43)
    with configuration_journal(cfg) as state:
        old = dict(state)
    old.update(remote_version=4, local_revision=2,
        effective={"heartbeat_interval":15,"audio_chunk_duration":30,"audio_chunk_overlap":0},
        last_valid={"heartbeat_interval":15,"audio_chunk_duration":30,"audio_chunk_overlap":0},
        local_values={"heartbeat_interval":30,"audio_chunk_duration":60,"audio_chunk_overlap":1},
        last_ack={"config_id":str(uuid4()),"success":True,
                  "effective_config":{"heartbeat_interval":15,"audio_chunk_duration":30,"audio_chunk_overlap":0}})
    atomic_write_json(configuration_path(cfg), old)
    restored = restore_configuration(replace(cfg, chunk_duration=600))
    assert (restored.heartbeat_interval, restored.chunk_duration, restored.chunk_overlap) == (15, 600, 1)
    with configuration_journal(restored) as state:
        assert (state["remote_version"], state["local_revision"]) == (4, 2)
        assert state["effective"] == state["last_valid"] == {"heartbeat_interval":15}
        assert state["last_ack"]["effective_config"] == {"heartbeat_interval":15}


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
@pytest.mark.parametrize("duration", [120, 600], ids=["fixed", "full-session"])
def test_central_duration_is_session_local(tmp_path, overlap, duration):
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
                      now + timedelta(seconds=600), duration, overlap)
    try:
        coordinator.handle_command(command)
        assert captured[0].chunk_duration == duration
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
