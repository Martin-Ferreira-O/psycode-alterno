"""Verificación de la tarea de Windows en un runner desechable."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

from psycode_agent import windows_install
from psycode_agent.filesystem import private_directory


def require_running(state_root):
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
    assert windows_install._powershell(windows_install.TASK + """
if ($task.State -ne 'Running' -or $task.Principal.RunLevel -ne 'Highest') {
    throw 'La tarea no está en ejecución con Highest'
}
if ($task.Principal.LogonType -ne 'Interactive' -or
    $task.Principal.UserId -notin @($sid, $identity.Name)) {
    throw 'La tarea no usa la cuenta operadora'
}
$trigger = @($task.Triggers)
if ($trigger.Count -ne 1 -or $trigger[0].CimClass.CimClassName -ne 'MSFT_TaskLogonTrigger' -or
    -not $trigger[0].Enabled -or $trigger[0].UserId -notin @($sid, $identity.Name)) {
    throw 'Falta el disparador al iniciar sesión con la cuenta operadora'
}
Write-Output 'Highest y disparador comprobados'
""") == "Highest y disparador comprobados"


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
                require_running(state)
                print("Guardar e iniciar registró Highest y arrancó el supervisor empaquetado.")

                windows_install.maintenance(profile, "maintenance-stop")
                assert windows_install.task_state() == "Disabled"
                windows_install._powershell(windows_install.TASK + """
$principal = New-ScheduledTaskPrincipal -UserId $sid -LogonType Interactive -RunLevel Limited
Set-ScheduledTask -TaskName $name -Principal $principal | Out-Null
""")
                windows_install.maintenance(profile, "maintenance-resume")
                require_running(state)
                print("La reanudación tras actualizar recuperó Highest de una tarea Limited.")
            finally:
                windows_install.maintenance(profile, "maintenance-remove")
        assert windows_install.task_state() == "Missing"


if __name__ == "__main__":
    main()
