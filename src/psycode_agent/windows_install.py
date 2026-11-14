"""Operaciones del instalador y del asistente bajo la cuenta que usa el micrófono."""

import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from time import monotonic, sleep

from .boxes import is_box
from .capture_observations import FAULT_LABELS, capture_indicator, read_last_fault, read_observation
from .config import AgentConfig, note_local_configuration
from .filesystem import durable_unlink, lock_file, open_private, private_directory
from .microphone import microphone_status
from .microphone_preferences import microphone_preference, save_microphone_preference
from .pairing import PairingError, _installation_lock, _validate_server, pair, resume_pairing
from .process_supervision import application_command, process_options, request_stop, runtime_root, update_gate
from .runtime import validate_config
from .settings_file import protected_config, read_private_text, read_settings, with_settings, write_private_text
from .windows_updates import update_diagnostic_lines

TASK = r"""
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$sid = $identity.User.Value
$name = 'PsycodeAgent-' + $sid
$tasks = Get-ScheduledTask -ErrorAction Stop | Where-Object { $_.TaskPath -eq '\' }
$task = $tasks | Where-Object TaskName -eq $name
$legacy = $tasks | Where-Object TaskName -eq 'PsycodeAgent'
"""


ASSISTANT_EXIT_EVENT = r"Local\PsycodeAgent.AssistantExit"


@contextmanager
def assistant_exit_event(*, create):
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    if create:
        open_event = kernel.CreateEventW
        open_event.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        open_event.restype = wintypes.HANDLE
        handle = open_event(None, False, False, ASSISTANT_EXIT_EVENT)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
    else:
        open_event = kernel.OpenEventW
        open_event.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        open_event.restype = wintypes.HANDLE
        handle = open_event(0x0002, False, ASSISTANT_EXIT_EVENT)  # EVENT_MODIFY_STATE
    try:
        yield kernel, handle
    finally:
        if handle:
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel.CloseHandle.restype = wintypes.BOOL
            kernel.CloseHandle(handle)


def request_assistant_exit(*, timeout=8):
    from ctypes import wintypes

    with assistant_lock() as first:
        if first:
            return True
    with assistant_exit_event(create=False) as (kernel, handle):
        if handle:
            kernel.SetEvent.argtypes = [wintypes.HANDLE]
            kernel.SetEvent.restype = wintypes.BOOL
            if not kernel.SetEvent(handle):
                return False
    deadline = monotonic() + timeout
    while True:
        with assistant_lock() as first:
            if first:
                return True
        if not handle or monotonic() >= deadline:
            return False
        sleep(.1)


@contextmanager
def assistant_lock():
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateMutexW
    create.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    handle = create(None, False, r"Local\PsycodeAgent.Assistant")
    error = ctypes.get_last_error()
    if not handle:
        raise ctypes.WinError(error)
    try:
        yield error != 183  # ERROR_ALREADY_EXISTS
    finally:
        close(handle)


def installed_config():
    return Path(os.environ["LOCALAPPDATA"]) / "Psycode" / "config" / "agent.dpapi"


def _powershell(script, *, timeout=25):
    program = Path(os.environ["SystemRoot"]) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    command = "$ErrorActionPreference = 'Stop'\n" + script
    encoded = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
    result = subprocess.run([str(program), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                            timeout=timeout, **{**process_options(), "stdout": subprocess.PIPE})
    if result.returncode:
        raise OSError("WINDOWS_TASK_OR_VOLUME_QUERY_FAILED")
    return result.stdout.decode("ascii", errors="replace").strip()


def _quote(value):
    return "'" + value.replace("'", "''") + "'"


def task_state():
    return _powershell(TASK + "if ($task) { [string]$task.State } else { 'Missing' }")


def start_agent(env_file):
    command = application_command("supervise", env_file)
    working_directory = Path(command[0]).parent
    script = TASK + f"""
if ($legacy -and ($legacy.Settings.Enabled -or $legacy.State -eq 'Running')) {{
    throw 'LEGACY_TASK_ENABLED'
}}
$register = @'
param([string]$sid)
$ErrorActionPreference = 'Stop'
if ([Security.Principal.WindowsIdentity]::GetCurrent().User.Value -ne $sid) {{
    throw 'AGENT_TASK_ACCOUNT_MISMATCH'
}}
$name = 'PsycodeAgent-' + $sid
$action = New-ScheduledTaskAction -Execute {_quote(command[0])} `
    -Argument {_quote(subprocess.list2cmdline(command[1:]))} -WorkingDirectory {_quote(str(working_directory))}
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $sid
$principal = New-ScheduledTaskPrincipal -UserId $sid -LogonType Interactive -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName $name
'@
$principal = [Security.Principal.WindowsPrincipal]::new($identity)
if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {{
    & ([ScriptBlock]::Create($register)) $sid
}} else {{
    $command = "& {{`n$register`n}} '$sid'"
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($command))
    $process = Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') -WorkingDirectory $PSHOME `
        -ArgumentList "-NoProfile -NonInteractive -EncodedCommand $encoded" -Verb RunAs -WindowStyle Hidden -Wait -PassThru
    if ($process.ExitCode -ne 0) {{ throw 'AGENT_TASK_REGISTRATION_FAILED' }}
}}
"""
    try:
        # La respuesta al UAC depende del usuario. No interrumpir el registro a medias.
        _powershell(script, timeout=None)
    except OSError:
        raise PairingError(
            "No se pudo registrar el inicio automático con los privilegios más altos. "
            "Vuelve a intentarlo y autoriza la solicitud de Windows con la misma cuenta operadora."
        ) from None


def _resume_registered_task():
    _powershell(TASK + """
if ($task) {
    Enable-ScheduledTask -InputObject $task | Out-Null
    if ($task.State -ne 'Running') { Start-ScheduledTask -InputObject $task }
}
""")


def _quiesce(env_file):
    _powershell(TASK + "if ($task) { Disable-ScheduledTask -InputObject $task | Out-Null }")
    _wait_stop(env_file, "$task")


def _wait_stop(env_file, task):
    if not request_stop(env_file, wait_seconds=45):
        raise PairingError("La detención coordinada sigue en curso. Espera y vuelve a intentarlo.")
    # La tarea puede tardar algo más que los locks en observar el fin del proceso.
    _powershell(TASK + rf"""
if ({task}) {{
    $scheduler = New-Object -ComObject 'Schedule.Service'
    $scheduler.Connect()
    $running = $scheduler.GetFolder('\').GetTask({task}.TaskName)
    $deadline = [DateTime]::UtcNow.AddSeconds(5)
    while ($running.GetInstances(0).Count -gt 0) {{
        if ([DateTime]::UtcNow -ge $deadline) {{ throw 'AGENT_TASK_EXIT_PENDING' }}
        Start-Sleep -Milliseconds 150
    }}
}}
""")


@contextmanager
def operation(env_file):
    private_directory(env_file.parent)
    with os.fdopen(open_private(env_file.parent / "maintenance.lock", os.O_CREAT | os.O_RDWR), "r+b") as stream:
        lock_file(stream, blocking=False)
        yield


def _wait_frozen_exit():
    if not getattr(sys, "frozen", False):
        return
    executable = _quote(sys.executable)
    _powershell(f"""
$deadline = [DateTime]::UtcNow.AddSeconds(8)
while (Get-Process -Name PsycodeAgent -ErrorAction SilentlyContinue | Where-Object {{
    $_.Id -ne {os.getpid()} -and $_.Path -eq {executable}
}}) {{
    if ([DateTime]::UtcNow -ge $deadline) {{ throw 'AGENT_PROCESS_EXIT_PENDING' }}
    Start-Sleep -Milliseconds 150
}}
""")


def _enabled():
    return _powershell(TASK + "[bool]($task -and $task.Settings.Enabled)") == "True"


def stop_for_update(env_file):
    root = runtime_root(env_file)
    private_directory(root)
    with update_gate(root) as idle:
        if idle:
            maintenance(env_file, "maintenance-stop")
        return idle


def maintenance(env_file, action):
    """Conservar la intención de arranque y bloquear reemplazos si no se pudo cerrar."""
    marker = env_file.parent / "resume-after-update"
    with operation(env_file):
        if action == "maintenance-resume":
            if marker.exists():
                try:
                    start_agent(env_file)
                except PairingError:
                    _resume_registered_task()
                    raise
                durable_unlink(marker)
            return
        if action == "maintenance-stop" and _enabled():
            write_private_text(marker, "enabled")
        try:
            _quiesce(env_file)
            if action in {"maintenance-stop", "maintenance-remove"}:
                _wait_frozen_exit()
        except (PairingError, OSError, subprocess.SubprocessError):
            if action == "maintenance-stop" and marker.exists():
                _resume_registered_task()
                # Si la instancia vieja sigue cerrando, su petición de parada
                # se conserva; el próximo inicio coordinado retira el marcador.
            raise
        if action == "maintenance-remove":
            _powershell(TASK + "if ($task) { Unregister-ScheduledTask -InputObject $task -Confirm:$false }")
        if action in {"maintenance-remove", "pause"}:
            durable_unlink(marker)


def _save(env_file, updates):
    with _installation_lock(env_file):
        original = read_private_text(env_file, protected=True)
        write_private_text(env_file, with_settings(original, updates), protected=True)


def _volume_state(path):
    import ctypes
    from ctypes import wintypes

    get_volume_path = ctypes.WinDLL("kernel32", use_last_error=True).GetVolumePathNameW
    get_volume_path.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    get_volume_path.restype = wintypes.BOOL
    mount = ctypes.create_unicode_buffer(32768)
    if not get_volume_path(str(path.resolve()), mount, len(mount)):
        return "No verificable"
    drive = Path(mount.value).drive
    if len(drive) != 2 or mount.value != drive + "\\":
        return "No verificable en este punto de montaje"
    try:
        state = _powershell(f"""
$v = Get-BitLockerVolume -MountPoint {_quote(drive)}
if ($v.ProtectionStatus -eq 'On' -and $v.VolumeStatus -eq 'FullyEncrypted') {{ 'Protected' }}
else {{ 'Unprotected' }}
""")
    except (OSError, subprocess.TimeoutExpired):
        return f"No verificable con esta cuenta ({drive})"
    return f"{'Protegido' if state == 'Protected' else 'Protección completa sin confirmar'} ({drive})"


PROFILE_KEYS = ("SMILE_USER", "SMILE_PASSWORD", "SMILE_CA_FILE")


def _smile_credentials(source):
    if not source.is_file():
        raise PairingError("Indica el archivo .env privado de la cuenta Smile.")
    values = read_settings(source)
    local = {key: values.get(key) or "" for key in PROFILE_KEYS}
    ca_file = local["SMILE_CA_FILE"]
    if (not local["SMILE_USER"] or not local["SMILE_PASSWORD"]
            or (ca_file and not (Path(ca_file).is_absolute() and Path(ca_file).is_file()))):
        raise PairingError("El archivo Smile debe contener usuario y contraseña y, si corresponde, una CA PEM local.")
    return local


def stage_profile(env_file, *, box, audio_input=None, source=None):
    """Preparar una sala sin tocar los ajustes del agente que está en ejecución."""
    with operation(env_file):
        if not is_box(box):
            raise PairingError("Indica el box del perfil tal como aparece en Gestión de PCs.")
        previous = read_settings(env_file)
        if (previous.get("PSYCODE_AGENT_TOKEN") or _retained_box(previous)) and previous.get("BOX_ID") != box:
            raise PairingError("Este equipo ya tiene una configuración para otro box.")
        if _pending(env_file):
            raise PairingError("Completa la recuperación antes de preparar otro perfil.")
        target = env_file.with_name("profile.dpapi")
        staged = read_settings(target)
        profile = staged if staged.get("BOX_ID") == box else {}
        profile["BOX_ID"] = box
        if audio_input is not None:
            profile["AUDIO_INPUT"] = audio_input.strip()
        if previous.get("BOX_ID") and previous["BOX_ID"] != box:
            # Una vinculación nueva tras un código rechazado puede corregir el
            # perfil. El colector anterior no se traslada a la sala corregida.
            profile.update({key: "" for key in PROFILE_KEYS})
        if source is not None:
            profile.update(_smile_credentials(source))
        write_private_text(target, with_settings("", profile), protected=True)


def _pending(env_file):
    return env_file.with_name("." + env_file.name + ".installation.json").exists()


def _retained_box(values):
    """Una credencial vacía conserva la asignación para recuperar los datos del box."""
    if values.get("PSYCODE_AGENT_TOKEN") == "" and values.get("PSYCODE_INTERNAL_BASE_URL"):
        return values.get("BOX_ID")
    return None


def unlink(env_file):
    with operation(env_file):
        if _pending(env_file):
            raise PairingError("Completa la recuperación antes de desvincular el equipo.")
        if not read_settings(env_file).get("PSYCODE_AGENT_TOKEN"):
            raise PairingError("Este equipo ya está sin vincular.")
        _quiesce(env_file)
        with _installation_lock(env_file):
            if _pending(env_file):
                raise PairingError("Completa la recuperación antes de desvincular el equipo.")
            durable_unlink(env_file.parent / "resume-after-update")
            original = read_private_text(env_file, protected=True)
            write_private_text(env_file, with_settings(original, {"PSYCODE_AGENT_TOKEN": ""}), protected=True)
    return "Equipo desvinculado. El agente está detenido y el inicio automático quedó desactivado."


def apply(env_file, server="", code="", *, recover=False, audio_input=None, audio_input_id=""):
    with operation(env_file):
        previous = read_settings(env_file)
        pending = _pending(env_file)
        if pending and not recover:
            raise PairingError("Hay una vinculación pendiente. Usa Recuperar vinculación.")
        if recover and not pending:
            raise PairingError("No hay una vinculación pendiente de recuperar.")
        linked = bool(previous.get("PSYCODE_AGENT_TOKEN"))
        if linked and code:
            raise PairingError("Desvincula este equipo antes de usar otro código temporal.")
        if not (recover or linked or code):
            raise PairingError("Introduce el código temporal que se generó en Gestión de PCs.")

        profile_path = env_file.with_name("profile.dpapi")
        profile = {} if recover or audio_input is not None else read_settings(profile_path)
        merged = {**previous, **profile}
        if audio_input is not None:
            if not linked:
                raise PairingError("Vincula el equipo antes de cambiar el micrófono.")
            audio_input = audio_input.strip()
            if audio_input:
                if not audio_input_id:
                    raise PairingError("No se pudo identificar el micrófono seleccionado en Windows.")
                result = microphone_status(audio_input, endpoint_id=audio_input_id)
                if result["state"] != "ready":
                    raise PairingError("El micrófono seleccionado no está disponible o no admite el formato de captura.")
                audio_input = result["selected"]
            else:
                audio_input_id = ""
        saved_server = (previous.get("PSYCODE_INTERNAL_BASE_URL") or "").strip().rstrip("/")
        if recover or audio_input is not None or (linked and not server):
            server = saved_server
        server = server.strip().rstrip("/")
        _validate_server(server)
        assigned = linked or _retained_box(previous)
        if assigned and saved_server != server:
            raise PairingError("Para cambiar de servidor, pide a soporte que migre la identidad y los datos pendientes.")
        box = merged.get("BOX_ID")
        if (box or linked) and not is_box(box):
            raise PairingError("El perfil local contiene un box inválido.")
        if assigned and box != previous.get("BOX_ID"):
            raise PairingError("Este equipo ya tiene una configuración para otro box.")
        merged.update(PSYCODE_INTERNAL_BASE_URL=server)
        merged.setdefault("AGENT_STATE_ROOT", str(env_file.parents[1] / "state"))

        if _powershell(TASK + "[bool]($legacy -and ($legacy.Settings.Enabled -or $legacy.State -eq 'Running'))") == "True":
            raise PairingError("Detecté el inicio anterior. Usa Importar instalación anterior para conservar identidad y pendientes.")

        was_enabled = _enabled()
        _quiesce(env_file)
        try:
            if box:
                validate_config(AgentConfig.from_values({
                    **merged, "PSYCODE_AGENT_TOKEN": merged.get("PSYCODE_AGENT_TOKEN") or "pending",
                }))
            root = Path(merged["AGENT_STATE_ROOT"])
            if not root.is_absolute():
                raise PairingError("La ruta de datos debe ser absoluta.")
            private_directory(root)
            if audio_input is not None:
                save_microphone_preference(env_file, box, audio_input, audio_input_id)
            else:
                # La recuperación reutiliza estos ajustes y conserva la identidad.
                _save(env_file, merged)
            if profile:
                durable_unlink(profile_path)
            if recover:
                resume_pairing(env_file=env_file)
            elif code:
                pair(server=server, code=code, env_file=env_file, validate_settings=True)
            installed = read_settings(env_file)
            if not installed.get("PSYCODE_AGENT_TOKEN"):
                raise PairingError("Aún falta confirmar la instalación con el servidor.")
            # This runs only after the existing coordinated stop/save path.
            # Record local edits even offline; never snapshot machine secrets.
            note_local_configuration(AgentConfig.from_values(installed), force=audio_input is not None)
            start_agent(env_file)
        except Exception:
            if was_enabled and linked:
                _resume_registered_task()
            raise
        durable_unlink(env_file.parent / "resume-after-update")
        report = "El agente se inicia en segundo plano. Comprueba su conexión en Gestión de PCs. "
        if audio_input is not None:
            report += f"Se guardó la selección de micrófono para {box}. "
        return report + _audio_status(*microphone_preference(env_file, installed))


def configure_smile(env_file, source):
    credentials = _smile_credentials(source)
    with operation(env_file):
        if _pending(env_file):
            raise PairingError("Completa la recuperación antes de importar las credenciales de Smile.")
        installed = read_private_text(env_file, protected=True)
        if not installed:
            raise PairingError("Vincula este equipo antes de importar las credenciales de Smile.")
        write_private_text(env_file, with_settings(installed, credentials), protected=True)
    return "Credenciales Smile guardadas. La asignación del colector se administra desde la web."


def import_legacy(env_file, source):
    with operation(env_file):
        if env_file.exists() or protected_config(source):
            raise PairingError("La importación requiere una instalación nueva y un archivo .env legado.")
        if source.with_name("." + source.name + ".installation.json").exists():
            raise PairingError("Completa la recuperación con la CLI anterior antes de importar.")
        values = read_settings(source)
        if not values.get("AGENT_STATE_ROOT") or not Path(values["AGENT_STATE_ROOT"]).is_absolute():
            raise PairingError("El archivo anterior debe identificar la ruta absoluta de los datos.")
        try:
            config = AgentConfig.from_values(values)
            _validate_server(config.backend_url)
            validate_config(config)
        except (TypeError, ValueError):
            raise PairingError("La configuración anterior debe tener identidad y servidor HTTPS válidos.") from None
        _powershell(TASK + """
if ($legacy) {
    if ($legacy.Principal.UserId -notin @($sid, $identity.Name)) { throw 'LEGACY_TASK_OTHER_USER' }
    Disable-ScheduledTask -InputObject $legacy | Out-Null
}
""")
        _wait_stop(source, "$legacy")
        _save(env_file, values)
        return "Identidad y ruta de datos importadas. Pulsa Guardar e iniciar para reanudar el agente."


def _audio_status(name, endpoint_id=""):
    result = microphone_status(name, endpoint_id=endpoint_id)
    if result["state"] == "ready":
        return (f"Micrófono detectado: {result['selected']}. "
                "La recepción de muestras se verifica en una sesión autorizada.")
    description = f"Micrófono configurado no disponible: {name}." if name else "Micrófono no disponible."
    return (f"{description} Conecta el dispositivo y comprueba los permisos "
            "de micrófono de Windows o cambia la entrada en Soporte.")


def _background_failure_reports(env_file):
    for action, label in (("supervise", "supervisor"), ("run", "agente"),
            ("maintenance-stop-idle", "detención automática para actualizar"),
            ("maintenance-stop", "detención para actualizar"), ("maintenance-resume", "reanudación tras actualizar"),
            ("maintenance-remove", "desinstalación")):
        try:
            sample = json.loads(env_file.with_name(f"{action}-failure.json").read_text(encoding="utf-8"))
            when = datetime.fromisoformat(sample["observed_at"]).astimezone()
            detail = sample["error_type"]
            if sample.get("location"):
                detail += f" en {sample['location']}"
            if type(sample.get("winerror")) is int:
                detail += f" (Windows {sample['winerror']})"
            elif type(sample.get("errno")) is int:
                detail += f" (errno {sample['errno']})"
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
        yield f"Último fallo del {label} ({when:%d-%m-%Y %H:%M:%S %z}): {detail}."


def diagnose(env_file):
    _, lines = _diagnostic_report(env_file)
    return "\n".join(lines)


def diagnostic_sections(env_file):
    sections, _ = _diagnostic_report(env_file)
    return sections


def _diagnostic_report(env_file):
    with operation(env_file):
        values = read_settings(env_file)
        # La prueba confirma acceso efectivo y cifrado DPAPI con la cuenta actual.
        path = env_file.parent / "dpapi-probe"
        try:
            write_private_text(path, "probe", protected=True)
            if read_private_text(path, protected=True) != "probe":
                raise OSError("DPAPI_PROBE_MISMATCH")
        finally:
            durable_unlink(path)
        root = runtime_root(env_file) if env_file.exists() else env_file.parents[1] / "state"
        private_directory(root)
        state = task_state()
        status = {"Missing": "Sin registrar", "Disabled": "En pausa", "Ready": "En espera",
                  "Queued": "En cola", "Running": "En ejecución"}.get(state, "Indeterminado")
        volume = _volume_state(root)
        linked = bool(values.get("PSYCODE_AGENT_TOKEN"))
        equipment = [
            f"Box registrado: {values.get('BOX_ID') or 'Pendiente'}",
            f"Credencial individual: {'Guardada con DPAPI' if linked else 'Pendiente'}",
            f"Inicio automático: {status}",
        ]
        storage = [
            "Configuración y datos: directorios privados accesibles, prueba DPAPI correcta.",
            f"BitLocker en el volumen de datos: {volume}.",
        ]
        smile = ("Credenciales locales configuradas" if values.get("SMILE_USER") and values.get("SMILE_PASSWORD")
                 else "Sin credenciales locales; se requieren en el colector designado")
        microphone = _audio_status(*microphone_preference(env_file, values))
        lines = [*equipment, *storage, f"Smile: {smile}.", microphone]
        connection = list(update_diagnostic_lines(env_file))
        if not volume.startswith("Protegido"):
            advice = ("Solicita al administrador que compruebe el volumen de datos con "
                      "Get-BitLockerVolume desde Windows PowerShell como administrador.")
            storage.append(advice)
            lines.append(advice)
        if linked:
            disk = f"Disco disponible: {shutil.disk_usage(root).free / 1024**3:.1f} GiB."
            storage.append(disk)
            lines.append(disk)
            box = values.get("BOX_ID")
            if is_box(box):
                _, capture_status = capture_indicator(read_observation(root, box))
                connection.append(f"Captura local: {capture_status}.")
                fault = read_last_fault(root, box)
                if fault is not None:
                    code = fault["code"]
                    connection.append(f"Último fallo de captura: {FAULT_LABELS[code]} ({code}).")
            try:
                sample = json.loads((root / "supervisor-status.json").read_text(encoding="utf-8"))
                age = (datetime.now(timezone.utc) - datetime.fromisoformat(sample["observed_at"])).total_seconds()
                if state == "Running" and age >= 0 and sample["state"] == "access_disabled":
                    connection.append("El servidor rechazó el acceso. Comprueba el registro central.")
            except (OSError, ValueError, KeyError, TypeError):
                pass
            connection.extend(_background_failure_reports(env_file))
            try:
                sample = json.loads((root / "control-status.json").read_text(encoding="utf-8"))
                phase, code = sample["phase"], sample["code"]
                if phase in {"connecting", "handshake", "sync", "ready", "application",
                             "storage", "disconnected", "access_disabled", "configuration"}:
                    detail = f" ({code})" if isinstance(code, str) and code.isascii() and code.isidentifier() and code.isupper() else ""
                    connection.append(f"Último estado del control WSS: {phase}{detail}.")
            except (OSError, ValueError, KeyError, TypeError):
                pass
            connection.append("Control central: comprueba la conexión actual en Gestión de PCs.")
        lines.extend(connection)
        sections = [
            ("Equipo e inicio automático", equipment),
            ("Micrófono", [microphone]),
            ("Protección y almacenamiento", storage),
            ("Smile", [f"{smile}."]),
        ]
        if connection:
            sections.append(("Conexión y actividad", connection))
        return sections, lines
