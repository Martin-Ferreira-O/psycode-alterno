"""Recolección de agenda con el perfil central y el descargador incluido."""
import hashlib
import json
import os
import time
import subprocess
import sys
import threading
from zoneinfo import ZoneInfo

from datetime import datetime, timezone
from pathlib import Path
import httpx
from .config import state_root
from .filesystem import private_directory, open_private, atomic_write_json
from .settings_file import protected_config, read_settings
from .smile_profile import POLL_SECONDS, fetch_profile

class CollectionObsolete(Exception):
    pass


def scraper_command(profile, *args):
    return [sys.executable, "-m", "psycode_agent.smile_scraper", "--url", profile.url, "--sin-tls", *args]


def scraper_environment(profile):
    if getattr(sys, "frozen", False):
        user, password = "217376122", "psycode"
    else:
        config_file = Path(os.getenv("PSYCODE_ENV_FILE", ".env"))
        credentials_file = config_file.with_name(".env") if protected_config(config_file) else config_file
        values = read_settings(credentials_file)
        user, password = values.get("USUARIO"), values.get("PASSWORD")
    if any(not value or not value.strip() or "\x00" in value for value in (user, password)):
        raise ValueError("SMILE_CREDENTIALS_MISSING_OR_INVALID")
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith("SMILE_")
           and key.upper() not in {"PSYCODE_ENV_FILE", "PSYCODE_AGENT_TOKEN", "USUARIO", "PASSWORD"}}
    env.update(SMILE_USER=user, SMILE_PASSWORD=password,
               SMILE_TIMEOUT_SECONDS=str(profile.request_timeout))
    return env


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
        if response.status_code in {403, 409} and response.json().get("error", {}).get("code") in {
            "AGENDA_SCOPE_FORBIDDEN", "AGENDA_CONFIGURATION_CHANGED", "AGENDA_REPORT_STALE",
            "SMILE_CATALOG_STALE",
        }:
            raise CollectionObsolete
        if response.status_code not in {200, 201}:
            raise RuntimeError("SMILE_TRANSPORT_FAILED")
        return response.json()["data"]

    def collect_once(self, profile):
        if (self.root / "review-required").exists():
            raise RuntimeError("SMILE_REVIEW_REQUIRED")
        pending = self.root / "pending.json"
        metadata = json.loads(pending.read_text()) if pending.exists() else None
        if metadata and metadata["source"] != profile.source:
            self.discard_pending()
            metadata = None
        fmt = metadata["format_version"] if metadata else profile.format
        report = self.root / ("report.json" if fmt == "smile.json.v1" else "report.xlsx")
        if metadata is None:
            env = scraper_environment(profile)
            operation = self._http("agenda-collections", json={"source": profile.source, "revision": profile.revision})
            if operation.get("catalogue_supported"):
                catalogue_path = self.root / "rooms.json"
                subprocess.run(scraper_command(profile, "--catalogo", "--salida", str(catalogue_path)),
                               timeout=profile.timeout, check=True, env=env,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
                with os.fdopen(open_private(catalogue_path, os.O_RDONLY), "r", encoding="utf-8") as stream:
                    raw_catalogue = stream.read(65537)
                if len(raw_catalogue) > 65536:
                    raise RuntimeError("SMILE_CATALOG_INVALID")
                operation = self._http("smile-room-catalogues", json={
                    "version": "1.0", "source": profile.source,
                    "collection_id": operation["collection_id"], "rooms": json.loads(raw_catalogue),
                })
            if not operation["boxes"]:
                return
            if fmt == "smile.excel.v1" and len(operation["boxes"]) != 1:
                raise RuntimeError("SMILE_EXCEL_REQUIRES_SINGLE_BOX")
            if "formats" in operation and fmt not in operation["formats"]:
                raise RuntimeError("SMILE_FORMAT_NOT_SUPPORTED")
            day = datetime.now(ZoneInfo(profile.timezone)).date().isoformat()
            command = scraper_command(
                profile, "--fecha", day, "--boxes", *[box.removeprefix("box-") for box in operation["boxes"]],
                "--formato", "json" if fmt == "smile.json.v1" else "xlsx", "--salida", str(report),
            )
            if operation.get("room_mapping"):
                mapping_path = self.root / "authorized-rooms.json"
                atomic_write_json(mapping_path, operation["room_mapping"])
                command.extend(["--room-map", str(mapping_path)])
            subprocess.run(command, timeout=profile.timeout, check=True, env=env,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            raw = report.read_bytes()
            if len(raw) > 10 * 1024 * 1024:
                raise RuntimeError("SMILE_REPORT_TOO_LARGE")
            now = datetime.now(timezone.utc)
            metadata = {"collection_id": operation["collection_id"], "source": profile.source,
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

    def discard_pending(self):
        for name in ("pending.json", "report.json", "report.xlsx"):
            (self.root / name).unlink(missing_ok=True)

    def run(self):
        profile = None
        next_collection = 0
        while not self.stop.is_set():
            try:
                current = fetch_profile(self.config)
                if current != profile or current is None:
                    profile, next_collection = current, 0
                    self.error = None
                if profile and time.monotonic() >= next_collection:
                    with self.check_lock:
                        if self.stop.is_set():
                            break
                        self.collect_once(profile)
                    next_collection = time.monotonic() + profile.interval
            except CollectionObsolete:
                self.discard_pending()
                next_collection = 0
            except subprocess.CalledProcessError:
                fd = open_private(self.root / "review-required", os.O_CREAT | os.O_WRONLY)
                os.close(fd)
                self.error = "SMILE_UNAVAILABLE"
                next_collection = time.monotonic() + profile.interval
            except Exception:
                self.error = "SMILE_UNAVAILABLE"
                if profile and time.monotonic() >= next_collection:
                    next_collection = time.monotonic() + profile.interval
            delay = POLL_SECONDS
            if profile and next_collection > time.monotonic():
                delay = min(delay, max(0, next_collection - time.monotonic()))
            self.stop.wait(delay)
