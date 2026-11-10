"""Consulta y descarga del instalador publicado en Psycode."""

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import subprocess
from tempfile import mkstemp
from time import monotonic, time

import httpx

from .filesystem import private_directory, publish_file
from .pairing import _validate_server
from .settings_file import read_settings

ENDPOINT = "/api/v1/internal/agent-updates/windows-x64"
VERSION = re.compile(r"(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})")
MAX_INSTALLER_BYTES = 512 * 1024 * 1024


class UpdateError(Exception):
    pass


class UpdateUnavailable(UpdateError):
    def __init__(self):
        super().__init__("Las actualizaciones no están disponibles por ahora. Puedes seguir usando Psycode Agent.")


@dataclass(frozen=True)
class Update:
    version: str
    size: int
    sha256: str


def installed_for_updates(executable):
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Psycode\Agent", 0,
                            winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            directory, _ = winreg.QueryValueEx(key, "InstallDir")
        return Path(executable).samefile(Path(directory) / "PsycodeAgent.exe")
    except (OSError, TypeError, ValueError):
        return False


def _source(config):
    try:
        values = read_settings(config)
        server = values.get("PSYCODE_INTERNAL_BASE_URL") or ""
        token = values.get("PSYCODE_AGENT_TOKEN") or ""
        _validate_server(server)
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}\.[A-Za-z0-9_-]{43,128}", token):
            raise ValueError
    except (OSError, ValueError):
        raise UpdateUnavailable() from None
    return server.rstrip("/") + ENDPOINT, {"Authorization": f"Agent {token}"}


def _parse_version(value):
    match = VERSION.fullmatch(value) if isinstance(value, str) else None
    return tuple(map(int, match.groups())) if match else ()


def _require_response(response):
    if response.status_code in (401, 403, 404):
        raise UpdateUnavailable()
    response.raise_for_status()


def check_for_update(config, installed, client):
    url, headers = _source(config)
    try:
        response = client.get(url, headers=headers, follow_redirects=False)
        _require_response(response)
        release = response.json()
        version = release["version"]
        candidate = _parse_version(version)
        current = _parse_version(installed)
        size = release["size"]
        digest = release["sha256"]
        if (not candidate or not current or type(size) is not int or not 0 < size <= MAX_INSTALLER_BYTES
                or not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)):
            raise ValueError
        if candidate > current:
            return Update(version, size, digest)
        return None
    except (httpx.HTTPError, httpx.InvalidURL):
        raise UpdateError("No se pudo consultar Psycode. Comprueba la conexión y vuelve a intentarlo.") from None
    except (ValueError, KeyError, TypeError):
        raise UpdateError("Psycode devolvió datos de actualización no válidos.") from None


def _save_asset(response, stream, update):
    _require_response(response)
    digest = hashlib.sha256()
    received = 0
    deadline = monotonic() + 600
    for block in response.iter_bytes():
        if monotonic() >= deadline:
            raise UpdateError("Se agotó el plazo de descarga de la actualización.")
        received += len(block)
        if received > update.size:
            break
        digest.update(block)
        stream.write(block)
    if received != update.size or digest.hexdigest() != update.sha256:
        raise UpdateError("El tamaño o SHA-256 del instalador no coincide con el publicado por Psycode.")


def download_update(config, update, client):
    url, headers = _source(config)
    directory = config.parent.parent / "updates"
    private_directory(directory)
    for previous in directory.glob("PsycodeAgent-Setup-*"):
        if previous.suffix not in {".exe", ".part"}:
            continue
        try:
            if time() - previous.stat().st_mtime > 86400:
                previous.unlink()
        except OSError:
            pass  # Un instalador abierto puede conservar su archivo hasta otro intento.

    fd, filename = mkstemp(prefix=f"PsycodeAgent-Setup-{update.version}-", suffix=".part", dir=directory)
    path = Path(filename)
    try:
        with os.fdopen(fd, "wb") as stream:
            with client.stream("GET", f"{url}/{update.version}", headers=headers, follow_redirects=False) as response:
                _save_asset(response, stream, update)
            stream.flush()
            os.fsync(stream.fileno())
        installer = path.with_suffix(".exe")
        publish_file(path, installer)
        return installer
    except (httpx.HTTPError, httpx.InvalidURL):
        raise UpdateError("No se pudo descargar la actualización desde Psycode.") from None
    finally:
        path.unlink(missing_ok=True)


def start_update(installer, executable):
    subprocess.Popen([str(installer), "/SP-", "/SILENT", "/NOCANCEL", "/NORESTART", "/PSYCODEUPDATE",
                      f"/DIR={Path(executable).parent}"], cwd=installer.parent)
