"""Regresiones de vinculación cifrada y mantenimiento del instalador."""

import base64
import ctypes
import os
from pathlib import Path
import runpy
import sys
from contextlib import contextmanager
from threading import Thread
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest

from psycode_agent import pairing, process_supervision, runtime, settings_file, windows_install
from psycode_agent.config import AgentConfig
from psycode_agent.filesystem import private_directory


@pytest.fixture
def protected_file(tmp_path, monkeypatch):
    def fake_dpapi(data, *, encrypt):
        return base64.b64encode(data) if encrypt else base64.b64decode(data, validate=True)

    monkeypatch.setattr(settings_file, "_dpapi", fake_dpapi)
    target = tmp_path / "config" / "agent.dpapi"
    private_directory(target.parent)
    return target


def test_windows_entry_self_check_without_provisioned_credentials(tmp_path, monkeypatch):
    from psycode_agent import audio_test, microphone, smile, smile_credentials

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PSYCODE_ENV_FILE", str(tmp_path / "not-provisioned.dpapi"))
    for key in ("SMILE_USER", "SMILE_PASSWORD", "USUARIO", "PASSWORD", "PSYCODE_AGENT_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(
        kernel32=SimpleNamespace(SetDllDirectoryW=lambda _: True),
    ), raising=False)

    def forbidden(*args, **kwargs):
        pytest.fail("El self-check no debe acceder a credenciales ni a la red.")

    monkeypatch.setattr(windows_install, "installed_config", forbidden)
    monkeypatch.setattr(smile, "load_credentials", forbidden)
    monkeypatch.setattr(smile_credentials, "load_credentials", forbidden)
    monkeypatch.setattr(httpx, "get", forbidden)
    monkeypatch.setattr(httpx, "post", forbidden)
    audio = Mock(return_value=b"synthetic PCM")
    monkeypatch.setattr(audio_test, "load_demo_audio", audio)
    status = Mock(return_value={"state": "MICROPHONE_AVAILABLE"})
    monkeypatch.setattr(microphone, "microphone_status", status)
    entry = Path(__file__).resolve().parents[2] / "packaging" / "windows" / "entry.py"
    monkeypatch.setattr(sys, "argv", [str(entry), "self-check"])

    assert runpy.run_path(str(entry))["main"]() == 0
    assert [call.args[0] for call in audio.call_args_list] == list(audio_test.SCENARIOS)
    status.assert_called_once_with()
    assert not list(tmp_path.iterdir())


def test_protected_installation_recovers_lost_confirmation(protected_file, monkeypatch):
    target = protected_file
    original = {"BOX_ID": "box-3", "OBSW_PASSWORD": r"synthetic'\${fixture}", "PSYCODE_AGENT_TOKEN": "old-token"}
    settings_file.write_private_text(target, settings_file.with_settings("", original), protected=True)
    agent = "a3c3ec51-77c7-4d53-aaf9-ea64e54ddf99"
    token = agent + "." + "Z" * 43
    attempts = []

    def post(url, **kwargs):
        if url.endswith("/vincular"):
            return httpx.Response(200, json={"success": True, "data": {
                "agent_id": agent, "box": "box-3", "api_key": token,
                "installation_id": kwargs["json"]["installation_id"], "confirmation_required": True,
            }})
        candidate = target.with_name(".agent.dpapi.candidate")
        intent = target.with_name(".agent.dpapi.installation.json")
        assert b"ABCDE" not in intent.read_bytes()
        assert token.encode() not in candidate.read_bytes()
        assert token in settings_file.read_private_text(candidate, protected=True)
        attempts.append(kwargs)
        if len(attempts) == 1:
            raise httpx.ReadTimeout("synthetic")
        return httpx.Response(200, json={"success": True, "data": {"agent_id": agent, "box": "box-3"}})

    monkeypatch.setattr(pairing.httpx, "post", post)
    with pytest.raises(pairing.PairingError):
        pairing.pair(server="https://example.test", code="ABCDE", env_file=target)
    assert settings_file.read_settings(target) == original
    assert pairing.resume_pairing(env_file=target) == "box-3"
    assert attempts[0] == attempts[1]
    assert token.encode() not in target.read_bytes()
    monkeypatch.setenv("PSYCODE_ENV_FILE", str(target))
    monkeypatch.setenv("PSYCODE_AGENT_TOKEN", "unrelated-token")
    config = AgentConfig.from_env()
    assert config.agent_token == token
    assert config.audio_input == ""


def test_upgrade_preserves_state_and_restarts_only_enabled_task(protected_file, monkeypatch):
    target = protected_file
    state = target.parent.parent / "state"
    state.mkdir()
    wav = state / "fragment.wav"
    wav.write_bytes(b"pending synthetic bytes")
    windows_install._save(target, {"AGENT_STATE_ROOT": str(state), "PSYCODE_AGENT_TOKEN": "old-token"})
    windows_install.save_microphone_preference(target, "box-3", "Cámara de la sala", "synthetic-endpoint")
    preference = target.with_suffix(".microphone.sqlite3")
    original_preference = preference.read_bytes()
    original = target.read_bytes()
    start = Mock()
    monkeypatch.setattr(windows_install, "_quiesce", Mock())
    monkeypatch.setattr(windows_install, "_enabled", Mock(side_effect=[True, False]))
    monkeypatch.setattr(windows_install, "start_agent", start)
    windows_install.maintenance(target, "maintenance-stop")
    windows_install.maintenance(target, "maintenance-resume")
    start.assert_called_once_with(target)
    start.reset_mock()
    windows_install.maintenance(target, "maintenance-stop")
    windows_install.maintenance(target, "maintenance-resume")
    start.assert_not_called()
    assert target.read_bytes() == original
    assert preference.read_bytes() == original_preference
    assert wav.read_bytes() == b"pending synthetic bytes"


def test_automatic_upgrade_keeps_task_running_while_capture_gate_is_held(protected_file, monkeypatch):
    root = windows_install.runtime_root(protected_file)
    private_directory(root)
    maintenance = Mock()
    monkeypatch.setattr(windows_install, "maintenance", maintenance)
    with windows_install.update_gate(root) as acquired:
        assert acquired
        assert not windows_install.stop_for_update(protected_file)
    maintenance.assert_not_called()
    assert windows_install.stop_for_update(protected_file)
    maintenance.assert_called_once_with(protected_file, "maintenance-stop")


def test_packaged_maintenance_records_failed_resume_and_allows_retry(protected_file, monkeypatch):
    from pathlib import Path
    from runpy import run_path

    entry = Path(__file__).resolve().parents[2] / "packaging" / "windows" / "entry.py"
    run_maintenance = run_path(str(entry))["run_maintenance"]
    marker = protected_file.with_name("resume-after-update")
    marker.write_text("enabled")
    monkeypatch.setattr(windows_install, "start_agent",
        Mock(side_effect=[OSError("private failure details"), None]))
    failure = protected_file.with_name("maintenance-resume-failure.json")
    with pytest.raises(OSError):
        run_maintenance(protected_file, "maintenance-resume")
    assert marker.exists()
    assert "private failure details" not in failure.read_text()
    assert "OSError" in failure.read_text()
    assert run_maintenance(protected_file, "maintenance-resume") == 0
    assert not marker.exists() and not failure.exists()


def test_uninstall_keeps_registration_when_coordinated_stop_fails(protected_file, monkeypatch):
    quiesce = Mock(side_effect=pairing.PairingError("synthetic timeout"))
    scheduler = Mock()
    monkeypatch.setattr(windows_install, "_quiesce", quiesce)
    monkeypatch.setattr(windows_install, "_powershell", scheduler)
    with pytest.raises(pairing.PairingError, match="synthetic timeout"):
        windows_install.maintenance(protected_file, "maintenance-remove")
    scheduler.assert_not_called()


@pytest.mark.skipif(sys.platform != "win32", reason="Eventos con nombre de Windows")
def test_uninstall_requests_assistant_exit_and_waits_for_mutex_release(monkeypatch):
    from ctypes import wintypes

    monkeypatch.setattr(windows_install, "ASSISTANT_EXIT_EVENT", rf"Local\PsycodeAgent.Test.{uuid4()}")
    running = [True]

    @contextmanager
    def assistant_lock():
        yield not running[0]

    monkeypatch.setattr(windows_install, "assistant_lock", assistant_lock)
    assert not windows_install.request_assistant_exit(timeout=.2)  # Asistente de una versión anterior.
    with windows_install.assistant_exit_event(create=True) as (kernel, handle):
        wait = kernel.WaitForSingleObject
        wait.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        wait.restype = wintypes.DWORD
        assert not windows_install.request_assistant_exit(timeout=.02)  # Aún en uso.
        assert wait(handle, 0) == 0
        result = []
        request = Thread(target=lambda: result.append(windows_install.request_assistant_exit(timeout=2)))
        request.start()
        try:
            assert wait(handle, 1500) == 0
            assert not result
            running[0] = False
        finally:
            request.join(timeout=3)
        assert result == [True]
    assert windows_install.request_assistant_exit()


@pytest.mark.parametrize("pending", [False, True])
def test_unlink_keeps_credential_if_stop_or_recovery_is_pending(protected_file, monkeypatch, pending):
    from psycode_agent.smile_credentials import _location
    smile, _ = _location(protected_file)
    smile.write_bytes(b"synthetic encrypted secret")
    windows_install._save(protected_file, {"BOX_ID": "box-3", "PSYCODE_AGENT_TOKEN": "old-token"})
    original = protected_file.read_bytes()
    intent = protected_file.with_name(".agent.dpapi.installation.json")
    if pending:
        intent.write_bytes(b"pending synthetic intent")
    stop = Mock(side_effect=pairing.PairingError("synthetic timeout"))
    monkeypatch.setattr(windows_install, "_quiesce", stop)

    with pytest.raises(pairing.PairingError, match="recuperación" if pending else "synthetic timeout"):
        windows_install.unlink(protected_file)

    assert protected_file.read_bytes() == original
    assert smile.read_bytes() == b"synthetic encrypted secret"
    if pending:
        assert intent.read_bytes() == b"pending synthetic intent"
        stop.assert_not_called()
    else:
        stop.assert_called_once_with(protected_file)


def test_unlink_stops_automatic_start_and_preserves_state_for_relinking(protected_file, tmp_path, monkeypatch):
    from psycode_agent.smile_credentials import _location
    smile, _ = _location(protected_file)
    smile.write_bytes(b"synthetic encrypted secret")
    server = "https://psycode.example.test"
    state = tmp_path / "previous-state"
    fragment = state / "fragments" / "pending.wav"
    fragment.parent.mkdir(parents=True)
    fragment.write_bytes(b"pending synthetic bytes")
    values = {
        "BOX_ID": "box-3", "PSYCODE_INTERNAL_BASE_URL": server, "PSYCODE_AGENT_TOKEN": "old-token",
        "AGENT_STATE_ROOT": str(state), "AUDIO_INPUT": "Micrófono sala 3",
        "OBSW_PASSWORD": "synthetic",
    }
    windows_install._save(protected_file, values)
    marker = protected_file.with_name("resume-after-update")
    marker.write_text("enabled", encoding="utf-8")
    start = Mock()

    def stop(env_file, _task):
        assert settings_file.read_settings(env_file)["PSYCODE_AGENT_TOKEN"] == "old-token"

    wait_stop = Mock(side_effect=stop)
    scheduler = Mock(return_value="False")
    monkeypatch.setattr(windows_install, "_wait_stop", wait_stop)
    monkeypatch.setattr(windows_install, "_powershell", scheduler)
    monkeypatch.setattr(windows_install, "start_agent", start)

    with pytest.raises(pairing.PairingError, match="Desvincula"):
        windows_install.apply(protected_file, server, "ABCDE")
    scheduler.assert_not_called()
    windows_install.unlink(protected_file)
    assert not smile.exists()
    wait_stop.assert_called_once_with(protected_file, "$task")
    assert "Disable-ScheduledTask" in scheduler.call_args.args[0]
    windows_install.maintenance(protected_file, "maintenance-resume")
    start.assert_not_called()
    assert not marker.exists()
    assert settings_file.read_settings(protected_file) == {**values, "PSYCODE_AGENT_TOKEN": ""}

    with pytest.raises(pairing.PairingError, match="cambiar de servidor"):
        windows_install.apply(protected_file, "https://other.example.test", "ABCDE")
    with pytest.raises(pairing.PairingError, match="otro box"):
        windows_install.stage_profile(protected_file, box="box-5", audio_input="Micrófono sala 5")

    monkeypatch.setattr(windows_install, "_quiesce", Mock())
    monkeypatch.setattr(windows_install, "_audio_status", Mock(return_value="synthetic"))
    agent = "a3c3ec51-77c7-4d53-aaf9-ea64e54ddf99"
    token = agent + "." + "Z" * 43

    def post(url, **kwargs):
        if url.endswith("/vincular"):
            assert kwargs["json"]["expected_box"] == "box-3"
            return httpx.Response(200, json={"success": True, "data": {
                "agent_id": agent, "box": "box-3", "api_key": token,
                "installation_id": kwargs["json"]["installation_id"], "confirmation_required": True,
            }})
        assert url.endswith("/confirmar")
        return httpx.Response(200, json={"success": True, "data": {"agent_id": agent, "box": "box-3"}})

    monkeypatch.setattr(pairing.httpx, "post", post)
    windows_install.apply(protected_file, server, "ABCDE")
    start.assert_called_once_with(protected_file)
    installed = settings_file.read_settings(protected_file)
    assert installed["PSYCODE_AGENT_TOKEN"] == token
    for key in ("BOX_ID", "PSYCODE_INTERNAL_BASE_URL", "AGENT_STATE_ROOT", "AUDIO_INPUT", "OBSW_PASSWORD"):
        assert installed[key] == values[key]
    assert fragment.read_bytes() == b"pending synthetic bytes"


def test_legacy_import_preserves_state_path_and_identity(protected_file, tmp_path, monkeypatch):
    legacy = tmp_path / "agent.env"
    settings = {
        "PSYCODE_INTERNAL_BASE_URL": "https://example.test", "PSYCODE_AGENT_TOKEN": "synthetic.token",
        "BOX_ID": "box-3", "OBSW_PASSWORD": "synthetic", "STREAM_URL": "rtsp://127.0.0.1:8554/box3",
        "AGENT_STATE_ROOT": str(tmp_path / "previous-state"),
    }
    original = settings_file.with_settings("", settings)
    legacy.write_text(original, encoding="utf-8")
    monkeypatch.setattr(windows_install, "_powershell", Mock())
    stop = Mock()
    monkeypatch.setattr(windows_install, "_wait_stop", stop)
    windows_install.import_legacy(protected_file, legacy)
    stop.assert_called_once_with(legacy, "$legacy")
    assert settings_file.read_settings(protected_file) == settings
    assert legacy.read_text(encoding="utf-8") == original


@pytest.mark.skipif(os.name != "nt", reason="DPAPI solo está disponible en Windows")
def test_dpapi_windows_round_trip(tmp_path):
    target = tmp_path / "probe.dpapi"
    settings_file.write_private_text(target, "synthetic private value", protected=True)
    assert b"synthetic private value" not in target.read_bytes()
    assert settings_file.read_private_text(target, protected=True) == "synthetic private value"


def test_preparing_a_profile_keeps_existing_microphone_without_legacy_smile_settings(protected_file):
    target = protected_file.with_name("profile.dpapi")
    expected = {"BOX_ID": "box-3", "AUDIO_INPUT": "Micrófono sala 3"}
    legacy = {**expected, "SMILE_USER": "synthetic", "SMILE_PASSWORD": "fixture-only"}
    settings_file.write_private_text(target, settings_file.with_settings("", legacy), protected=True)
    windows_install.stage_profile(protected_file, box="box-3")
    assert settings_file.read_settings(target) == expected
    assert not protected_file.exists()


@pytest.mark.parametrize("use_profile", [False, True])
def test_apply_assigns_box_from_central_and_recovers_audio_settings(protected_file, tmp_path, monkeypatch, use_profile):
    box = "box-3" if use_profile else "box-18"
    audio_input = "Micrófono sala 3" if use_profile else ""
    if use_profile:
        windows_install.stage_profile(protected_file, box=box, audio_input=audio_input)
    monkeypatch.setattr(windows_install, "_powershell", Mock(return_value="False"))
    monkeypatch.setattr(windows_install, "_quiesce", Mock())
    monkeypatch.setattr(windows_install, "_audio_status", Mock(return_value="synthetic"))
    start = Mock()
    monkeypatch.setattr(windows_install, "start_agent", start)
    agent = "a3c3ec51-77c7-4d53-aaf9-ea64e54ddf99"
    confirm = Mock(side_effect=[
        httpx.ReadTimeout("synthetic"),
        httpx.Response(200, json={"success": True, "data": {"agent_id": agent, "box": box}}),
    ])

    def post(url, **kwargs):
        if url.endswith("/vincular"):
            assert kwargs["json"].get("expected_box") == (box if use_profile else None)
            return httpx.Response(200, json={"success": True, "data": {
                "agent_id": agent, "box": box, "api_key": agent + "." + "Z" * 43,
                "installation_id": kwargs["json"]["installation_id"], "confirmation_required": True,
            }})
        candidate = protected_file.with_name(".agent.dpapi.candidate")
        assert audio_input in settings_file.read_private_text(candidate, protected=True)
        return confirm(**kwargs)

    monkeypatch.setattr(pairing.httpx, "post", post)
    with pytest.raises(pairing.PairingError):
        windows_install.apply(protected_file, "https://example.test", "ABCDE")
    start.assert_not_called()
    assert settings_file.read_settings(protected_file).get("AUDIO_INPUT") == (audio_input if use_profile else None)
    assert not protected_file.with_name("profile.dpapi").exists()
    windows_install.apply(protected_file, recover=True)
    start.assert_called_once_with(protected_file)
    assert confirm.call_args_list[0] == confirm.call_args_list[1]
    installed = settings_file.read_settings(protected_file)
    assert installed["BOX_ID"] == box
    assert (installed.get("AUDIO_INPUT") or "") == audio_input

    assert confirm.call_count == 2


def test_audio_selection_is_loaded_on_restart_and_scoped_to_the_box(protected_file, monkeypatch):
    settings = {"BOX_ID": "box-3", "AUDIO_INPUT": "Cámara USB", "PSYCODE_AGENT_TOKEN": "synthetic.token",
                "PSYCODE_INTERNAL_BASE_URL": "https://example.test",
                "AGENT_STATE_ROOT": str(protected_file.parents[1] / "state")}
    windows_install._save(protected_file, settings)
    monkeypatch.setenv("PSYCODE_ENV_FILE", str(protected_file))
    monkeypatch.setenv("AUDIO_INPUT", "Otro micrófono")
    monkeypatch.setattr(windows_install, "_powershell", Mock(return_value="False"))
    quiesce = Mock()
    monkeypatch.setattr(windows_install, "_quiesce", quiesce)
    restarted = []
    monkeypatch.setattr(windows_install, "start_agent", lambda _: restarted.append(AgentConfig.from_env()))
    probe = Mock(return_value={"state": "ready", "selected": "Cámara USB"})
    monkeypatch.setattr(windows_install, "microphone_status", probe)

    assert (AgentConfig.from_env().audio_input, AgentConfig.from_env().audio_input_id) == ("Cámara USB", "")
    report = windows_install.apply(protected_file, audio_input="Cámara USB", audio_input_id="camera-1")
    assert "Se guardó la selección de micrófono para box-3" in report
    assert (restarted[-1].audio_input, restarted[-1].audio_input_id) == ("Cámara USB", "camera-1")
    assert windows_install.microphone_preference(protected_file, {"BOX_ID": "box-4"}) == ("", "")
    assert settings_file.read_settings(protected_file) == settings

    quiesce.reset_mock()
    probe.return_value = {"state": "MICROPHONE_NOT_FOUND"}
    with pytest.raises(pairing.PairingError, match="no está disponible"):
        windows_install.apply(protected_file, audio_input="Cámara USB", audio_input_id="camera-2")
    quiesce.assert_not_called()
    assert AgentConfig.from_env().audio_input_id == "camera-1"

    windows_install.apply(protected_file, audio_input="")
    assert (restarted[-1].audio_input, restarted[-1].audio_input_id) == ("", "")


def test_audio_diagnostic_enumerates_the_configured_input(monkeypatch):
    probe = Mock(return_value={"state": "ready", "selected": "Micrófono USB"})
    monkeypatch.setattr(windows_install, "microphone_status", probe)
    assert "Micrófono USB" in windows_install._audio_status("Micrófono USB", "synthetic-endpoint")
    probe.assert_called_once_with("Micrófono USB", endpoint_id="synthetic-endpoint")


def test_scheduled_agent_uses_highest_privileges_for_the_operating_account(
    protected_file, tmp_path, monkeypatch,
):
    executable = tmp_path / "Psycode Agent" / "PsycodeAgent.exe"
    monkeypatch.setattr(windows_install, "application_command", lambda action, env_file: [
        str(executable), action, "--env-file", str(env_file),
    ])
    scheduler = Mock()
    monkeypatch.setattr(windows_install, "_powershell", scheduler)

    windows_install.start_agent(protected_file)

    script, = scheduler.call_args.args
    assert f"-Execute '{executable}'" in script
    assert f"-WorkingDirectory '{executable.parent}'" in script
    assert "-UserId $sid -LogonType Interactive -RunLevel Highest" in script
    assert "-AtLogOn -User $sid" in script
    assert "-Verb RunAs" in script
    assert "::GetCurrent().User.Value -ne $sid" in script
    assert "} '$sid'" in script


@pytest.mark.parametrize(("is_admin", "launch_result", "origin", "expected", "opens"), [
    (False, 5, None, 1, False),  # UAC cancelado
    (False, 42, None, 0, False),  # Windows inició otro proceso
    (False, None, "S-1-5-21-100", 1, False),
    (True, None, "S-1-5-21-200", 1, False),
    (True, None, "S-1-5-21-100", 0, True),
    (True, None, None, 0, True),
])
def test_windows_entry_only_opens_the_assistant_as_admin(
    protected_file, monkeypatch, is_admin, launch_result, origin, expected, opens,
):
    sid = "S-1-5-21-100"
    elevate = Mock(return_value=launch_result)
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(
        kernel32=SimpleNamespace(SetDllDirectoryW=lambda _: True),
        shell32=SimpleNamespace(IsUserAnAdmin=lambda: is_admin, ShellExecuteW=elevate),
        user32=SimpleNamespace(MessageBoxW=Mock()),
    ), raising=False)
    launch = Mock()
    monkeypatch.setitem(sys.modules, "psycode_agent.windows_assistant", SimpleNamespace(launch=launch))
    profile = Mock(return_value=protected_file)
    monkeypatch.setattr(windows_install, "installed_config", profile)
    monkeypatch.setattr(windows_install, "_powershell", Mock(return_value=sid))
    entry = Path(__file__).resolve().parents[2] / "packaging" / "windows" / "entry.py"
    arguments = ["--elevated-assistant", origin] if origin else []
    monkeypatch.setattr(sys, "argv", [str(entry), *arguments])

    with pytest.raises(SystemExit) as result:
        runpy.run_path(str(entry), run_name="__main__")
    assert result.value.code == expected
    if opens:
        launch.assert_called_once_with(protected_file)
    else:
        launch.assert_not_called()
        profile.assert_not_called()
    if launch_result is not None:
        elevate.assert_called_once_with(
            None, "runas", sys.executable, f"--elevated-assistant {sid}", str(Path(sys.executable).parent), 1,
        )
    else:
        elevate.assert_not_called()


@pytest.mark.parametrize("resume_after_update", [False, True])
def test_registration_failure_reactivates_the_previous_task(
    protected_file, monkeypatch, resume_after_update,
):
    windows_install._save(protected_file, {
        "BOX_ID": "box-7", "PSYCODE_AGENT_TOKEN": "synthetic-token",
        "PSYCODE_INTERNAL_BASE_URL": "https://example.test",
    })
    previous = settings_file.read_settings(protected_file)
    marker = protected_file.with_name("resume-after-update")
    if resume_after_update:
        marker.touch()
    monkeypatch.setattr(windows_install, "_enabled", lambda: True)
    monkeypatch.setattr(windows_install, "_quiesce", Mock())

    def powershell(script, **kwargs):
        if "-RunLevel Highest" in script:
            raise OSError("synthetic UAC cancellation")
        return "False"

    scheduler = Mock(side_effect=powershell)
    monkeypatch.setattr(windows_install, "_powershell", scheduler)
    with pytest.raises(pairing.PairingError, match="privilegios más altos"):
        if resume_after_update:
            windows_install.maintenance(protected_file, "maintenance-resume")
        else:
            windows_install.apply(protected_file)

    rollback_script, = scheduler.call_args.args
    assert "Enable-ScheduledTask -InputObject $task" in rollback_script
    assert "Start-ScheduledTask -InputObject $task" in rollback_script
    assert "Register-ScheduledTask" not in rollback_script
    assert settings_file.read_settings(protected_file)["PSYCODE_AGENT_TOKEN"] == previous["PSYCODE_AGENT_TOKEN"]
    assert marker.exists() == resume_after_update


@pytest.mark.parametrize(("action", "module", "location", "label"), [
    ("supervise", process_supervision, "process_supervision.supervisor_lock", "supervisor"),
    ("run", runtime, "runtime.process_lock", "agente"),
])
def test_windows_entry_reports_background_failure_without_private_data(
    protected_file, monkeypatch, action, module, location, label,
):
    windows_install._save(protected_file, {
        "BOX_ID": "box-7", "PSYCODE_AGENT_TOKEN": "synthetic-token",
        "PSYCODE_INTERNAL_BASE_URL": "https://example.test",
        "AGENT_STATE_ROOT": str(protected_file.parents[1] / "state"),
    })
    failure = PermissionError(13, "synthetic private detail", str(protected_file))
    failure.winerror = 5
    monkeypatch.setattr(module, "open_private", Mock(side_effect=failure))
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(
        kernel32=SimpleNamespace(SetDllDirectoryW=lambda _: True),
        shell32=SimpleNamespace(IsUserAnAdmin=lambda: True),
    ), raising=False)
    entry = Path(__file__).resolve().parents[2] / "packaging" / "windows" / "entry.py"
    monkeypatch.setattr(sys, "argv", [str(entry), action, "--env-file", str(protected_file)])

    with pytest.raises(SystemExit) as result:
        runpy.run_path(str(entry), run_name="__main__")
    assert result.value.code == 1

    monkeypatch.setattr(windows_install, "task_state", lambda: "Ready")
    monkeypatch.setattr(windows_install, "_volume_state", lambda _: "Protegido")
    monkeypatch.setattr(windows_install, "_audio_status", lambda *_: "Micrófono simulado.")
    report = windows_install.diagnose(protected_file)
    saved = protected_file.with_name(f"{action}-failure.json").read_text(encoding="utf-8")
    assert f"Último fallo del {label}" in report
    assert "PermissionError" in report
    assert f"psycode_agent.{location}:" in report
    assert "(Windows 5)" in report
    assert "synthetic private detail" not in saved
    assert "synthetic-token" not in saved
    assert str(protected_file) not in saved
