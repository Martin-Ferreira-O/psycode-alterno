"""Consulta y descarga del instalador publicado en Psycode."""

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import ssl
import subprocess
from tempfile import mkstemp
from time import monotonic, time
from uuid import UUID, uuid4

import httpx

from .filesystem import atomic_write_json, private_directory, publish_file
from .pairing import _validate_server
from .settings_file import read_settings

ENDPOINT = "/api/v2/internal/agent-updates/windows-x64"
VERSION = re.compile(r"(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})")
MAX_INSTALLER_BYTES = 512 * 1024 * 1024
REQUEST_HEADER = "X-Psycode-Update-Request"


class UpdateError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class UpdateUnavailable(UpdateError):
    pass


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
        config.stat()
        values = read_settings(config)
    except (OSError, UnicodeError):
        raise UpdateUnavailable("PROFILE_UNREADABLE",
            "No se pudo leer el perfil de Psycode Agent con esta cuenta de Windows.") from None
    try:
        server = values.get("PSYCODE_INTERNAL_BASE_URL") or ""
        token = values.get("PSYCODE_AGENT_TOKEN") or ""
        _validate_server(server)
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}\.[A-Za-z0-9_-]{43,128}", token):
            raise ValueError
    except ValueError:
        raise UpdateUnavailable("PROFILE_INVALID",
            "El perfil de Psycode Agent tiene una dirección o credencial de equipo inválida.") from None
    return server.rstrip("/") + ENDPOINT, {"Authorization": f"Agent {token}"}


def _parse_version(value):
    match = VERSION.fullmatch(value) if isinstance(value, str) else None
    return tuple(map(int, match.groups())) if match else ()


def _require_response(response, operation):
    status = response.status_code
    messages = {
        401: ("HTTP_401", "Psycode no pudo validar el acceso de este equipo."),
        403: ("HTTP_403", "Psycode denegó el acceso de este equipo a las actualizaciones."),
        404: ("HTTP_404", "La publicación solicitada ya no está disponible. Vuelve a buscar actualizaciones."
              if operation == "download" else "Psycode no tiene una publicación de actualización disponible."),
    }
    if status in messages:
        raise UpdateUnavailable(*messages[status])
    if not response.is_success:
        action = "consultar Psycode" if operation == "check" else "descargar la actualización desde Psycode"
        raise UpdateError("HTTP_ERROR", f"No se pudo {action} (HTTP {status}).")


def _network_error(exc, operation):
    if isinstance(exc, httpx.TimeoutException):
        return UpdateError("TIMEOUT", "Se agotó el tiempo de espera de la actualización.")
    cause = exc
    seen = set()
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        if isinstance(cause, ssl.SSLError):
            return UpdateError("TLS_ERROR", "No se pudo establecer una conexión segura con Psycode. Revisa el certificado y la fecha del equipo.")
        cause = cause.__cause__ or cause.__context__
    action = "consultar Psycode" if operation == "check" else "descargar la actualización desde Psycode"
    return UpdateError("NETWORK_ERROR", f"No se pudo {action}. Comprueba la conexión y vuelve a intentarlo.")


def _record_update(config, operation, version, code, *, request_id=None, http_status=None):
    diagnostic = {"observed_at": datetime.now(timezone.utc).isoformat(), "operation": operation,
                  "version": version if _parse_version(version) else None, "code": code}
    if request_id is not None:
        diagnostic["request_id"] = request_id
    if http_status is not None:
        diagnostic["http_status"] = http_status
    try:
        atomic_write_json(config.parent / f"update-{operation}.json", diagnostic)
    except OSError:
        pass  # Un fallo del diagnóstico no impide mostrar el error original.


def update_diagnostic_lines(config):
    import json

    for operation, label in (("check", "consulta de actualización"), ("download", "descarga de actualización")):
        try:
            sample = json.loads((config.parent / f"update-{operation}.json").read_text(encoding="utf-8"))
            when = datetime.fromisoformat(sample["observed_at"]).astimezone()
            code = sample["code"]
            if not isinstance(code, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]{1,63}", code):
                continue
            request_id = UUID(sample["request_id"]) if isinstance(sample.get("request_id"), str) else None
            version = sample.get("version")
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            continue
        detail = f"Última {label} ({when:%d-%m-%Y %H:%M:%S %z}): {code}."
        if _parse_version(version):
            detail += f" Versión {version}."
        if request_id is not None and request_id.version == 4:
            detail += f" Solicitud {request_id}."
        yield detail


def check_for_update(config, installed, client):
    request_id = None
    http_status = None
    try:
        url, headers = _source(config)
        request_id = headers[REQUEST_HEADER] = str(uuid4())
        response = client.get(url, headers=headers, follow_redirects=False)
        http_status = response.status_code
        _require_response(response, "check")
        release = response.json()
        version = release["version"]
        candidate = _parse_version(version)
        current = _parse_version(installed)
        size = release["size"]
        digest = release["sha256"]
        if (not candidate or not current or type(size) is not int or not 0 < size <= MAX_INSTALLER_BYTES
                or not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)):
            raise ValueError
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError, UpdateError) as exc:
        if isinstance(exc, UpdateError):
            error = exc
        elif isinstance(exc, (httpx.HTTPError, httpx.InvalidURL)):
            error = _network_error(exc, "check")
        else:
            error = UpdateError("INVALID_METADATA", "Psycode devolvió datos de actualización no válidos.")
        _record_update(config, "check", installed, error.code, request_id=request_id, http_status=http_status)
        raise error from None
    code = "UPDATE_AVAILABLE" if candidate > current else "UP_TO_DATE"
    _record_update(config, "check", version, code, request_id=request_id, http_status=http_status)
    return Update(version, size, digest) if candidate > current else None


def _save_asset(response, stream, update):
    _require_response(response, "download")
    digest = hashlib.sha256()
    received = 0
    deadline = monotonic() + 600
    for block in response.iter_bytes():
        if monotonic() >= deadline:
            raise UpdateError("TIMEOUT", "Se agotó el plazo de descarga de la actualización.")
        received += len(block)
        if received > update.size:
            break
        digest.update(block)
        stream.write(block)
    if received != update.size:
        raise UpdateError("SIZE_MISMATCH", "El tamaño o SHA-256 del instalador no coincide con el publicado por Psycode.")
    if digest.hexdigest() != update.sha256:
        raise UpdateError("HASH_MISMATCH", "El tamaño o SHA-256 del instalador no coincide con el publicado por Psycode.")


def _prepare_download(directory):
    private_directory(directory)
    for previous in directory.glob("PsycodeAgent-Setup-*"):
        if previous.suffix not in {".exe", ".part"}:
            continue
        try:
            if time() - previous.stat().st_mtime > 86400:
                previous.unlink()
        except OSError:
            pass  # Un instalador abierto puede conservar su archivo hasta otro intento.


def download_update(config, update, client):
    path = request_id = http_status = None
    try:
        url, headers = _source(config)
        directory = config.parent.parent / "updates"
        _prepare_download(directory)
        fd, filename = mkstemp(prefix=f"PsycodeAgent-Setup-{update.version}-", suffix=".part", dir=directory)
        path = Path(filename)
        request_id = headers[REQUEST_HEADER] = str(uuid4())
        with os.fdopen(fd, "wb") as stream:
            with client.stream("GET", f"{url}/{update.version}", headers=headers, follow_redirects=False) as response:
                http_status = response.status_code
                _save_asset(response, stream, update)
            stream.flush()
            os.fsync(stream.fileno())
        installer = path.with_suffix(".exe")
        publish_file(path, installer)
    except (httpx.HTTPError, httpx.InvalidURL, OSError, UpdateError) as exc:
        if isinstance(exc, UpdateError):
            error = exc
        elif isinstance(exc, OSError):
            error = UpdateError("LOCAL_WRITE_FAILED", "Windows no pudo guardar el instalador verificado.")
        else:
            error = _network_error(exc, "download")
        _record_update(config, "download", update.version, error.code, request_id=request_id, http_status=http_status)
        raise error from None
    finally:
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
    _record_update(config, "download", update.version, "VERIFIED", request_id=request_id, http_status=http_status)
    return installer


def start_update(installer, executable):
    subprocess.Popen([str(installer), "/SP-", "/SILENT", "/NOCANCEL", "/NORESTART", "/PSYCODEUPDATE",
                      f"/DIR={Path(executable).parent}"], cwd=installer.parent)
