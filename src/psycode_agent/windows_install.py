"""Operaciones del instalador y del asistente bajo la cuenta que ejecuta OBS."""

import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from urllib.parse import urlsplit

from .boxes import is_box
from .config import AgentConfig, local_stream_url
from .filesystem import durable_unlink, lock_file, open_private, private_directory
from .obs_controller import OBSController
from .pairing import PairingError, _installation_lock, _validate_server, pair, resume_pairing
from .process_supervision import application_command, process_options, request_stop, runtime_root, update_gate
from .runtime import validate_config
from .settings_file import protected_config, read_private_text, read_settings, with_settings, write_private_text
from .windows_dependencies import capture_bin_dir, obs_executable, obs_settings
from .windows_media import mediamtx_command, uses_local_relay

TASK = r"""
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$sid = $identity.User.Value
$name = 'PsycodeAgent-' + $sid
$tasks = Get-ScheduledTask -ErrorAction Stop | Where-Object { $_.TaskPath -eq '\' }
$task = $tasks | Where-Object TaskName -eq $name
$legacy = $tasks | Where-Object TaskName -eq 'PsycodeAgent'
"""


def installed_config():
    return Path(os.environ["LOCALAPPDATA"]) / "Psycode" / "config" / "agent.dpapi"


def _powershell(script):
    program = Path(os.environ["SystemRoot"]) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    command = "$ErrorActionPreference = 'Stop'\n" + script
    encoded = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
    result = subprocess.run([str(program), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                            timeout=25, **{**process_options(), "stdout": subprocess.PIPE})
    if result.returncode:
        raise OSError("WINDOWS_TASK_OR_VOLUME_QUERY_FAILED")
    return result.stdout.decode("ascii", errors="replace").strip()


def _quote(value):
    return "'" + value.replace("'", "''") + "'"


def task_state():
    return _powershell(TASK + "if ($task) { [string]$task.State } else { 'Missing' }")


def start_agent(env_file):
    command = application_command("supervise", env_file)
    _powershell(TASK + f"""
if ($legacy -and ($legacy.Settings.Enabled -or $legacy.State -eq 'Running')) {{
    throw 'LEGACY_TASK_ENABLED'
}}
$action = New-ScheduledTaskAction -Execute {_quote(command[0])} -Argument {_quote(subprocess.list2cmdline(command[1:]))}
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $sid
$principal = New-ScheduledTaskPrincipal -UserId $sid -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName $name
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
                start_agent(env_file)
                durable_unlink(marker)
            return
        if action == "maintenance-stop" and _enabled():
            write_private_text(marker, "enabled")
        _quiesce(env_file)
        if action in {"maintenance-stop", "maintenance-remove"}:
            _wait_frozen_exit()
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


PROFILE_KEYS = ("SMILE_USER", "SMILE_PASSWORD", "SMILE_URL", "SMILE_CA_FILE")


def _stream_ready(value):
    try:
        stream = urlsplit(value or "")
        return (stream.scheme == "rtsp" and bool(stream.hostname)
                and stream.username is None and stream.password is None and not stream.fragment
                and (stream.port is None or stream.port > 0))
    except ValueError:
        return False


def _validate_smile(values):
    if not values.get("SMILE_SOURCE") or values.get("SMILE_COMMAND"):
        return
    try:
        url = urlsplit(values.get("SMILE_URL") or "")
        ca_file = values.get("SMILE_CA_FILE")
        if (url.scheme == "https" and url.hostname and not (url.username or url.password or url.query or url.fragment)
                and url.path.rstrip("/").endswith("/index.php")
                and values.get("SMILE_USER") and values.get("SMILE_PASSWORD")
                and (not ca_file or (Path(ca_file).is_absolute() and Path(ca_file).is_file()))):
            return
    except ValueError:
        pass
    raise PairingError("El perfil del colector Smile está incompleto. Pide a soporte que lo prepare nuevamente.")


def stage_profile(env_file, *, box, stream, source=None, smile_source=None):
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
        profile.update(BOX_ID=box, STREAM_URL=stream or profile.get("STREAM_URL") or previous.get("STREAM_URL"))
        if not _stream_ready(profile["STREAM_URL"]):
            raise PairingError("El perfil requiere la URL RTSP de MediaMTX para este box.")
        if previous.get("BOX_ID") and previous["BOX_ID"] != box:
            # Una vinculación nueva tras un código rechazado puede corregir el
            # perfil. El colector anterior no se traslada a la sala corregida.
            profile.update({key: "" for key in (*PROFILE_KEYS, "SMILE_SOURCE", "SMILE_COMMAND")})
        if smile_source:
            if source is None or not source.is_file():
                raise PairingError("Indica el archivo .env privado de la cuenta Smile.")
            supplied = read_settings(source)
            profile.update({key: supplied.get(key) or "" for key in PROFILE_KEYS})
            profile.update(SMILE_SOURCE=smile_source, SMILE_COMMAND="")
            _validate_smile(profile)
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


def _obs_running(executable):
    return _powershell(
        "$session = (Get-Process -Id $PID).SessionId; "
        f"[bool](Get-Process -Name {_quote(executable.stem)} -ErrorAction SilentlyContinue | "
        "Where-Object { $_.SessionId -eq $session })"
    ) == "True"


def apply(env_file, server="", code="", *, recover=False, stream_override=None):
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
        profile = {} if recover else read_settings(profile_path)
        merged = {**previous, **profile}
        if stream_override is not None:
            if not linked or not _stream_ready(stream_override):
                raise PairingError("Indica una URL RTSP sin credenciales para el box vinculado.")
            merged["STREAM_URL"] = stream_override
        saved_server = (previous.get("PSYCODE_INTERNAL_BASE_URL") or "").strip().rstrip("/")
        if recover or stream_override is not None or (linked and not server):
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
        if box and not merged.get("STREAM_URL"):
            merged["STREAM_URL"] = local_stream_url(box)
        if merged.get("STREAM_URL") and not _stream_ready(merged["STREAM_URL"]):
            raise PairingError("La fuente de audio debe ser una URL RTSP sin credenciales.")
        merged.update(PSYCODE_INTERNAL_BASE_URL=server)
        merged.setdefault("AGENT_STATE_ROOT", str(env_file.parents[1] / "state"))
        _validate_smile(merged)

        executable = obs_executable(merged)
        binaries = capture_bin_dir(merged)
        if not executable or not binaries:
            raise PairingError("Ejecuta nuevamente el instalador de Psycode Agent para reparar OBS y FFmpeg.")
        merged.update(OBS_EXECUTABLE=str(executable), CAPTURE_BIN_DIR=str(binaries))
        if _powershell(TASK + "[bool]($legacy -and ($legacy.Settings.Enabled -or $legacy.State -eq 'Running'))") == "True":
            raise PairingError("Detecté el inicio anterior. Usa Importar instalación anterior para conservar identidad y pendientes.")

        was_enabled = _enabled()
        _quiesce(env_file)
        try:
            merged.update(obs_settings(merged, executable, is_running=_obs_running))
            if box:
                validate_config(AgentConfig.from_values({
                    **merged, "PSYCODE_AGENT_TOKEN": merged.get("PSYCODE_AGENT_TOKEN") or "pending",
                }))
            root = Path(merged["AGENT_STATE_ROOT"])
            if not root.is_absolute():
                raise PairingError("La ruta de datos debe ser absoluta.")
            private_directory(root)
            # La recuperación reutiliza estos ajustes y deriva la fuente del
            # box confirmado cuando la instalación no tenía una fuente propia.
            _save(env_file, merged)
            if profile:
                durable_unlink(profile_path)
            if recover:
                resume_pairing(env_file=env_file)
            elif code:
                pair(server=server, code=code, env_file=env_file, automatic_audio=True)
            installed = read_settings(env_file)
            if not installed.get("PSYCODE_AGENT_TOKEN"):
                raise PairingError("Aún falta confirmar la instalación con el servidor.")
        except Exception:
            if was_enabled and linked:
                start_agent(env_file)
            raise
        start_agent(env_file)
        durable_unlink(env_file.parent / "resume-after-update")
        stream = installed.get("STREAM_URL")
        audio = ("El agente prepara el relay local. Revisa el resultado en Diagnóstico cuando el inicio automático esté en ejecución."
                 if uses_local_relay(stream) and mediamtx_command() else _audio_status(stream))
        return ("El agente se inicia en segundo plano. Comprueba su conexión en Gestión de PCs. "
                + audio)


def configure_smile(env_file, source, smile_source):
    current = read_settings(env_file)
    stage_profile(env_file, box=current.get("BOX_ID"), stream=None, source=source, smile_source=smile_source)
    return apply(env_file, current["PSYCODE_INTERNAL_BASE_URL"])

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
            raise PairingError("La configuración anterior debe tener identidad, contraseña OBS y servidor HTTPS válidos.") from None
        _powershell(TASK + """
if ($legacy) {
    if ($legacy.Principal.UserId -notin @($sid, $identity.Name)) { throw 'LEGACY_TASK_OTHER_USER' }
    Disable-ScheduledTask -InputObject $legacy | Out-Null
}
""")
        _wait_stop(source, "$legacy")
        _save(env_file, values)
        return "Identidad y ruta de datos importadas. Pulsa Guardar e iniciar para reanudar el agente."


def _audio_status(value):
    if not _stream_ready(value):
        return "La fuente se asignará al vincular este equipo."
    source = urlsplit(value)
    try:
        with socket.create_connection((source.hostname, source.port or 554), timeout=2):
            return "El servidor RTSP acepta conexiones TCP. La pista de audio se verifica durante una sesión autorizada."
    except OSError:
        if uses_local_relay(value):
            if not mediamtx_command():
                return "MediaMTX local no responde y falta su instalación. Vuelve a ejecutar el instalador de Psycode Agent."
            return ("MediaMTX local no responde. Comprueba el inicio automático y que estén disponibles "
                    "el puerto TCP 8554 y el puerto UDP 8890 de este equipo.")
        return "El servidor RTSP no responde. Comprueba que esté iniciado o ajusta la URL en Soporte."


def diagnose(env_file):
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
        lines = [f"Box registrado: {values.get('BOX_ID') or 'Pendiente'}",
                 f"Credencial individual: {'Guardada con DPAPI' if values.get('PSYCODE_AGENT_TOKEN') else 'Pendiente'}",
                 f"Inicio automático: {status}",
                 "Configuración y datos: directorios privados accesibles, prueba DPAPI correcta.",
                 f"BitLocker en el volumen de datos: {volume}.",
                 f"OBS Studio: {'Detectado' if obs_executable(values) else 'Reparar con el instalador'}.",
                 f"FFmpeg y ffprobe: {'Detectados' if capture_bin_dir(values) else 'Reparar con el instalador'}.",
                 f"Smile: {'Perfil de colector configurado' if values.get('SMILE_SOURCE') else 'Sin perfil local; solo se requiere en el colector designado'}.",
                 f"Audio RTSP · {_audio_status(values.get('STREAM_URL'))}"]
        if not volume.startswith("Protegido"):
            lines.append("Solicita al administrador que compruebe el volumen de datos con Get-BitLockerVolume desde Windows PowerShell como administrador.")
        if values.get("PSYCODE_AGENT_TOKEN"):
            config = AgentConfig.from_values(values)
            obs = OBSController(config)
            try:
                obs.connect()
                obs.status()
                lines.append("OBS WebSocket: responde. El audio se comprueba con una sesión autorizada.")
            except Exception:
                lines.append("OBS WebSocket: abre OBS y pulsa Guardar e iniciar para sincronizar su configuración.")
            finally:
                obs.disconnect()
            lines.append(f"Disco disponible: {shutil.disk_usage(root).free / 1024**3:.1f} GiB.")
            try:
                sample = json.loads((root / "supervisor-status.json").read_text(encoding="utf-8"))
                age = (datetime.now(timezone.utc) - datetime.fromisoformat(sample["observed_at"])).total_seconds()
                if state == "Running" and age >= 0 and sample["state"] == "access_disabled":
                    lines.append("El servidor rechazó el acceso. Comprueba el registro central.")
            except (OSError, ValueError, KeyError, TypeError):
                pass
            lines.append("Control central: comprueba la conexión actual en Gestión de PCs.")
        return "\n".join(lines)
