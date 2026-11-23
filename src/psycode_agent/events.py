"""Outbox técnica durable; un corte conserva identidad al reconectar/reiniciar."""
import json
import os
import threading
import time
from datetime import datetime, timezone
from uuid import uuid4

import httpx

from .config import state_root
from .filesystem import atomic_write_json, lock_file, open_private, private_directory

_mutex = threading.RLock()
_boot_id = str(uuid4())
_causes = {"", "UNKNOWN", "TIMEOUT", "CONNECTION_ERROR", "HTTP_ERROR", "DISK_LOW",
           "STORAGE_WARNING", "STORAGE_CRITICAL", "LOCAL_WRITE_FAILED", "RECOVERY_REQUIRED"}


class ConnectivityJournal:
    def __init__(self, config):
        self.config = config
        self.root = state_root(config) / config.box_id / "connectivity"
        private_directory(self.root)
        self.path = self.root / "events.json"

    def _read(self):
        if not self.path.exists():
            return {"version": 1, "channels": {}, "events": {}}
        data = json.loads(self.path.read_text(encoding="utf-8"))
        if data.get("version") != 1 or not isinstance(data.get("events"), dict) or not isinstance(data.get("channels"), dict):
            raise RuntimeError("CONNECTIVITY_JOURNAL_INVALID")
        return data

    def _locked(self, fn):
        with _mutex:
            fd = open_private(self.root / "events.lock", os.O_CREAT | os.O_RDWR)
            with os.fdopen(fd, "r+b") as stream:
                lock_file(stream)
                return fn()

    def record(self, channel, available, cause=""):
        if channel not in {"https", "wss", "storage"} or type(available) is not bool:
            raise ValueError("INVALID_CONNECTIVITY_EVENT")
        if cause not in _causes:
            cause = "UNKNOWN"
        def update():
            data = self._read()
            previous = data["channels"].get(channel)
            if previous is None and available:
                return None
            if previous and previous["available"] == available and not (channel == "storage" and not available and previous.get("cause") != cause):
                return None
            now = datetime.now(timezone.utc)
            tick = time.monotonic()
            outage_id = previous["outage_id"] if available else str(uuid4())
            duration = None
            if available:
                if previous.get("boot_id") == _boot_id:
                    duration = max(0, int((tick - previous["started_monotonic"]) * 1000))
                else:
                    # UTC sobrevive reinicios; no inventar duración si el reloj retrocedió.
                    delta = (now - datetime.fromisoformat(previous["started_at"])).total_seconds()
                    duration = int(delta * 1000) if delta >= 0 else None
            event_id = str(uuid4())
            event = {"event_id": event_id, "session_id": None,
                     "kind": channel + (".reconnected" if available else ".disconnected"),
                     "occurred_at": now.isoformat(), "outage_id": outage_id,
                     "duration_ms": duration, "cause": previous.get("cause", "") if available else cause}
            data["events"][event_id] = event
            data["channels"][channel] = {"available": available, "outage_id": outage_id,
                "started_at": now.isoformat(), "started_monotonic": tick, "boot_id": _boot_id, "cause": cause}
            atomic_write_json(self.path, data)
            return event_id
        return self._locked(update)

    def pending(self):
        return self._locked(lambda: list(self._read()["events"].values())[:64])

    def sync(self):
        events = self.pending()
        if not events:
            return 0
        response = httpx.post(self.config.backend_url.rstrip("/") + "/api/v2/internal/agent-events",
            headers={"Authorization": "Agent " + self.config.agent_token},
            json={"version": "1.0", "events": events}, timeout=self.config.http_timeout)
        # Un servidor antiguo no soporta el endpoint: retener eventos sin alterar audio/control.
        if response.status_code not in (200, 201):
            return 0
        try:
            receipt = response.json()
            ids = receipt["data"]["accepted_event_ids"]
            expected = {item["event_id"] for item in events}
            if receipt.get("success") is not True or not isinstance(ids, list) or set(ids) != expected:
                return 0
        except (ValueError, TypeError, KeyError):
            return 0
        def acknowledge():
            data = self._read()
            for event_id in expected:
                data["events"].pop(event_id, None)
            # Una caída antes de publicar repite los mismos event_id; el servidor deduplica.
            atomic_write_json(self.path, data)
        self._locked(acknowledge)
        return len(expected)
