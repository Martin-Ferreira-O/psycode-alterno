"""Puente al descargador HTTP Smile.

La CLI incluida escribe su JSON nativo. Un comando externo recibe la ruta
como último argumento, con formato configurado explícitamente.
La CLI incluida conserva el JSON nativo y permite XLSX por box.
"""
import hashlib
import json
import os
import shlex
import subprocess
import sys
import threading
from zoneinfo import ZoneInfo

from .settings_file import protected_config, read_settings
from datetime import datetime, timezone
from pathlib import Path
import httpx
from .config import state_root
from .filesystem import private_directory, open_private, atomic_write_json

class SmileCollector:
    def __init__(self, config):
        self.config = config
        self.stop = threading.Event()
        self.check_lock = threading.Lock()
        self.last_sync = None
        self.error = None
        self.root = state_root(config) / config.box_id / "smile"
        private_directory(self.root)

    def _http(self, endpoint, **kwargs):
        response = httpx.post(self.config.backend_url + "/api/v1/internal/" + endpoint,
            headers={"Authorization": "Agent " + self.config.agent_token},
            timeout=self.config.http_timeout, **kwargs)
        if response.status_code not in {200, 201}:
            raise RuntimeError("SMILE_TRANSPORT_FAILED")
        return response.json()["data"]

    def collect_once(self):
        if (self.root / "review-required").exists():
            raise RuntimeError("SMILE_REVIEW_REQUIRED")
        pending = self.root / "pending.json"
        if pending.exists():
            fmt = json.loads(pending.read_text())["format_version"]
        else:
            fmt = getattr(self.config, "smile_format", "smile.excel.v1" if self.config.smile_command else "smile.json.v1")
        report = self.root / ("report.json" if fmt == "smile.json.v1" else "report.xlsx")
        if not pending.exists():
            operation = self._http("agenda-collections", json={"source": self.config.smile_source})
            if operation.get('catalogue_supported') and not self.config.smile_command:
                catalogue_path = self.root / 'rooms.json'
                command = [sys.executable, '-m', 'psycode_agent.smile_scraper', '--env-file',
                    str(Path(os.getenv('PSYCODE_ENV_FILE', '.env')).resolve()), '--catalogo',
                    '--salida', str(catalogue_path)]
                subprocess.run(command, timeout=self.config.smile_timeout, check=True,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
                with os.fdopen(open_private(catalogue_path, os.O_RDONLY), 'r', encoding='utf-8') as stream:
                    raw_catalogue = stream.read(65537)
                if len(raw_catalogue) > 65536:
                    raise RuntimeError('SMILE_CATALOG_INVALID')
                rooms = json.loads(raw_catalogue)
                operation = self._http('smile-room-catalogues', json={
                    'version': '1.0', 'source': self.config.smile_source,
                    'collection_id': operation['collection_id'], 'rooms': rooms,
                })
                if not operation['boxes']:
                    return  # Catálogo válido, todavía sin salas autorizadas; no publicar agenda vacía.
            now = datetime.now(timezone.utc)
            env_file = os.getenv("PSYCODE_ENV_FILE", ".env")
            values = read_settings(env_file) if protected_config(env_file) else os.environ
            day = now.astimezone(ZoneInfo(values.get("SMILE_TIMEZONE", "America/Santiago"))).date().isoformat()
            command_environment = None
            if self.config.smile_command:
                if protected_config(env_file):
                    command_environment = {**os.environ, **{
                        key: value for key, value in values.items() if key.startswith("SMILE_") and value is not None
                    }}
                command = [*shlex.split(self.config.smile_command, posix=os.name != "nt"), str(report)]
            else:
                if fmt not in {"smile.json.v1", "smile.excel.v1"}:
                    raise RuntimeError("SMILE_FORMAT_NOT_SUPPORTED")
                if fmt == "smile.excel.v1" and len(operation["boxes"]) != 1:
                    raise RuntimeError("SMILE_EXCEL_REQUIRES_SINGLE_BOX")
                command = [sys.executable, "-m", "psycode_agent.smile_scraper", "--env-file",
                    str(Path(os.getenv("PSYCODE_ENV_FILE", ".env")).resolve()), "--fecha", day,
                    "--boxes", *[box.removeprefix("box-") for box in operation["boxes"]],
                    "--formato", "json" if fmt == "smile.json.v1" else "xlsx", "--salida", str(report)]
                if operation.get('room_mapping'):
                    mapping_path = self.root / 'authorized-rooms.json'
                    atomic_write_json(mapping_path, operation['room_mapping'])
                    command.extend(['--room-map', str(mapping_path)])
            if "formats" in operation and fmt not in operation["formats"]:
                raise RuntimeError("SMILE_FORMAT_NOT_SUPPORTED")
            # La salida original imprime citas; suprimir stdout/stderr en operación.
            subprocess.run(command,
                timeout=self.config.smile_timeout, check=True, env=command_environment, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
            raw = report.read_bytes()
            if len(raw) > 10 * 1024 * 1024:
                raise RuntimeError("SMILE_REPORT_TOO_LARGE")
            now = datetime.now(timezone.utc)
            metadata = {"collection_id": operation["collection_id"], "source": self.config.smile_source,
                "agenda_date": day, "obtained_at": now.isoformat(),
                "boxes": operation["boxes"], "format_version": fmt, "outcome": "valid",
                "checksum": hashlib.sha256(raw).hexdigest()}
            temporary = pending.with_suffix(".part")
            with os.fdopen(open_private(temporary, os.O_CREAT | os.O_TRUNC | os.O_WRONLY), "w") as f:
                json.dump(metadata, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temporary, pending)
        metadata = json.loads(pending.read_text())
        with report.open("rb") as stream:
            result = self._http("agenda-reports", data={"metadata": json.dumps(metadata)},
                                files={"archivo": (report.name, stream, "application/json" if fmt == "smile.json.v1" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
        if result["collection_id"] != metadata["collection_id"] or result["outcome"] != "valid":
            raise RuntimeError("SMILE_INVALID_RECEIPT")
        pending.unlink()
        report.unlink()
        self.last_sync = metadata["obtained_at"]
        self.error = None

    def run(self):
        while not self.stop.is_set():
            try:
                with self.check_lock:
                    if self.stop.is_set():
                        break
                    self.collect_once()
            except subprocess.CalledProcessError:
                # La CLI no distingue acceso rechazado de otros fallos de datos.
                # Conservar su política: no repetir credenciales a ciegas.
                fd = open_private(self.root / "review-required", os.O_CREAT | os.O_WRONLY)
                os.close(fd)
                self.error = "SMILE_UNAVAILABLE"
            except Exception:
                self.error = "SMILE_UNAVAILABLE"
            self.stop.wait(self.config.smile_interval)
