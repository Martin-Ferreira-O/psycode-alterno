"""Localización de dependencias y preparación del WebSocket de OBS en Windows."""

from configparser import ConfigParser, Error as IniError
import json
import os
from pathlib import Path
import secrets
import sys

from .pairing import PairingError
from .settings_file import write_private_text


def _absolute_file(value):
    return value and Path(value).is_absolute() and Path(value).is_file()


def obs_executable(values):
    configured = values.get("OBS_EXECUTABLE")
    if _absolute_file(configured):
        return Path(configured)
    if os.name == "nt":
        import winreg

        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    with winreg.OpenKey(hive, r"SOFTWARE\OBS Studio", 0, winreg.KEY_READ | view) as key:
                        folder, _ = winreg.QueryValueEx(key, "")
                except OSError:
                    continue
                if isinstance(folder, str) and folder:
                    candidate = Path(folder) / "bin" / "64bit" / "obs64.exe"
                    if _absolute_file(candidate):
                        return candidate
    for root in (os.getenv("ProgramW6432"), os.getenv("ProgramFiles")):
        if root:
            candidate = Path(root) / "obs-studio" / "bin" / "64bit" / "obs64.exe"
            if _absolute_file(candidate):
                return candidate
    return None


def capture_bin_dir(values):
    candidates = [values.get("CAPTURE_BIN_DIR")]
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).parent / "FFmpeg" / "bin")
    candidates.extend(part.strip('"') for part in os.get_exec_path())
    for folder in filter(None, candidates):
        path = Path(folder)
        if path.is_absolute() and all(_absolute_file(path / name) for name in ("ffmpeg.exe", "ffprobe.exe")):
            return path
    return None


def obs_settings(values, executable, *, is_running):
    # OBS conserva su contraseña en el archivo nativo del plugin. La copia que
    # usa el agente se cifra con DPAPI al guardar su configuración.
    if not os.environ.get("APPDATA"):
        raise PairingError("Windows no pudo localizar el perfil de OBS de esta cuenta.")
    if (executable.parents[2] / "portable_mode").exists() or (executable.parents[2] / "portable_mode.txt").exists():
        raise PairingError("OBS está en modo portátil. Usa una instalación estándar de OBS para configurar la captura.")
    root = Path(os.environ["APPDATA"]) / "obs-studio"
    path = root / "plugin_config" / "obs-websocket" / "config.json"
    try:
        if path.exists():
            settings = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(settings, dict):
                raise ValueError()
        else:
            settings = {}
            for name in ("user.ini", "global.ini"):
                ini = ConfigParser(interpolation=None)
                ini.read(root / name, encoding="utf-8-sig")
                if ini.has_section("OBSWebSocket"):
                    old = ini["OBSWebSocket"]
                    if (old.getboolean("ServerEnabled", False) and old.getboolean("AuthRequired", True)
                            and old.get("ServerPassword")):
                        return _obs_connection(old.getint("ServerPort", 4455), old["ServerPassword"])
                    raise PairingError("Activa el servidor WebSocket con autenticación en OBS y vuelve al asistente.")
        port = settings.get("server_port", 4455)
        password = settings.get("server_password") or values.get("OBSW_PASSWORD") or secrets.token_urlsafe(24)
        connection = _obs_connection(port, password)
        if (settings.get("server_enabled") is True and settings.get("auth_required") is True
                and settings.get("server_password")):
            return connection
    except (ValueError, IniError) as exc:
        if isinstance(exc, PairingError):
            raise
        raise PairingError("La configuración WebSocket de OBS necesita reparación desde OBS Studio.") from None
    if is_running(executable):
        raise PairingError("Cierra OBS Studio y vuelve a intentar para configurar su conexión segura.")
    path.parent.mkdir(parents=True, exist_ok=True)
    settings.update(server_enabled=True, auth_required=True, server_port=port, server_password=password, first_load=False)
    write_private_text(path, json.dumps(settings, ensure_ascii=False))
    return connection


def _obs_connection(port, password):
    if type(port) is not int or not 1 <= port <= 65535 or not isinstance(password, str) or not password.strip():
        raise ValueError("INVALID_OBS_WEBSOCKET_SETTINGS")
    return {"OBSW_HOST": "127.0.0.1", "OBSW_PORT": str(port), "OBSW_PASSWORD": password}
