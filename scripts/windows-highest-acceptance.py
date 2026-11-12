"""Verificación de la tarea de Windows en un runner desechable."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

from psycode_agent import windows_install
from psycode_agent.filesystem import private_directory


def require_running(state_root, executable):
    status = state_root / "supervisor-status.json"
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            if json.loads(status.read_text(encoding="utf-8"))["state"] == "running":
                break
        except (OSError, ValueError):
            pass
        time.sleep(0.2)
    else:
        raise AssertionError("El supervisor empaquetado no arrancó")
    snapshot = json.loads(windows_install._powershell(windows_install.TASK + r"""
[xml]$definition = Export-ScheduledTask -TaskName $name -TaskPath '\'
$principal = $definition.Task.Principals.Principal
$trigger = $definition.Task.Triggers.LogonTrigger
function Is-OperatingUser([string]$user) {
    if ($user -eq $sid) { return $true }
    if (-not $user) { return $false }
    try {
        return ([Security.Principal.NTAccount]::new($user)).Translate(
            [Security.Principal.SecurityIdentifier]).Value -eq $sid
    } catch { return $false }
}
@{
    state = [string]$task.State
    run_level = [string]$principal.RunLevel
    logon_type = [string]$principal.LogonType
    principal_matches = (Is-OperatingUser $principal.UserId)
    logon_trigger_matches = ($trigger -and $trigger.Enabled -ne 'false' -and (Is-OperatingUser $trigger.UserId))
    working_directory = [string]$definition.Task.Actions.Exec.WorkingDirectory
} | ConvertTo-Json -Compress
"""))
    assert snapshot == {
        "state": "Running",
        "run_level": "HighestAvailable",
        "logon_type": "InteractiveToken",
        "principal_matches": True,
        "logon_trigger_matches": True,
        "working_directory": str(executable.parent),
    }, snapshot


def main():
    executable = Path("dist/PsycodeAgent/PsycodeAgent.exe").resolve(strict=True)
    windows_install._powershell(windows_install.TASK + """
$caller = [Security.Principal.WindowsPrincipal]::new($identity)
if (-not $caller.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw 'La verificación necesita el token elevado del runner Windows'
}
if ($task -or $legacy) { throw 'La verificación requiere un runner sin tareas previas de Psycode' }
""")
    with TemporaryDirectory(prefix="psycode-startup-") as folder:
        root = Path(folder)
        profile = root / "config" / "agent.dpapi"
        state = root / "state"
        private_directory(profile.parent)
        windows_install._save(profile, {
            "BOX_ID": "box-7",
            "PSYCODE_AGENT_TOKEN": "synthetic-only",
            "PSYCODE_INTERNAL_BASE_URL": "https://127.0.0.1:1",
            "AGENT_STATE_ROOT": str(state),
            "HTTP_TIMEOUT": "1",
            "CLOSE_RESERVE_BYTES": "4096",
        })

        def command(action, env_file):
            return [str(executable), action, "--env-file", str(env_file)]

        with patch.object(windows_install, "application_command", command), patch.object(
            windows_install, "_audio_status", return_value="Micrófono simulado.",
        ):
            try:
                windows_install.apply(profile)
                require_running(state, executable)
                print("Guardar e iniciar registró Highest y arrancó el supervisor empaquetado.")

                windows_install.maintenance(profile, "maintenance-stop")
                assert windows_install.task_state() == "Disabled"
                windows_install._powershell(windows_install.TASK + """
$principal = New-ScheduledTaskPrincipal -UserId $sid -LogonType Interactive -RunLevel Limited
Set-ScheduledTask -TaskName $name -Principal $principal | Out-Null
""")
                windows_install.maintenance(profile, "maintenance-resume")
                require_running(state, executable)
                print("La reanudación tras actualizar recuperó Highest de una tarea Limited.")
            finally:
                windows_install.maintenance(profile, "maintenance-remove")
        assert windows_install.task_state() == "Missing"


if __name__ == "__main__":
    main()
