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
from datetime import datetime, timezone
from pathlib import Path
import httpx
from .config import state_root
from .filesystem import private_directory, open_private

class SmileCollector:
    def __init__(self, config):
        self.config = config
        self.stop = threading.Event()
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
            now = datetime.now(timezone.utc)
            day = now.astimezone(ZoneInfo(os.getenv("SMILE_TIMEZONE", "America/Santiago"))).date().isoformat()
            if self.config.smile_command:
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
            if "formats" in operation and fmt not in operation["formats"]:
                raise RuntimeError("SMILE_FORMAT_NOT_SUPPORTED")
            # La salida original imprime citas; suprimir stdout/stderr en operación.
            subprocess.run(command,
                timeout=self.config.smile_timeout, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
