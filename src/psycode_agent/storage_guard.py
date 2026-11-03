"""Autonomía estimada y reserva física, separada de WAV pendientes."""
import os
import math
import json
import shutil
import time
from pathlib import Path

from .config import state_root
from .filesystem import open_private, private_directory, sync_directory, durable_unlink, atomic_write_json


class StorageGuard:
    def __init__(self, config, *, clock=None, disk_usage=None):
        self.config = config
        self.root = state_root(config)
        self.reserve = self.root / "close-reserve.bin"
        self.clock = clock or time.monotonic
        self.disk_usage = disk_usage or shutil.disk_usage
        self._previous = None
        self.rate_path = self.root / "recording-rate.json"
        try:
            with os.fdopen(open_private(self.rate_path, os.O_RDONLY), "r", encoding="utf-8") as stream:
                cached_rate = json.load(stream)["bytes_per_second"]
            self._rate = float(cached_rate) if isinstance(cached_rate, (int, float)) and math.isfinite(cached_rate) and cached_rate >= 0 else 0.0
        except (OSError, ValueError, TypeError, KeyError):
            self._rate = 0.0
        self._prepared = (self.reserve.is_file() and not self.reserve.is_symlink()
            and self.reserve.stat().st_size == int(getattr(config, "reserve_bytes", 256 * 1024**2)))

    def prepare(self):
        private_directory(self.root)
        size = int(getattr(self.config, "reserve_bytes", 256 * 1024 * 1024))
        if self.reserve.exists() and self.reserve.stat().st_size == size:
            self._prepared = True
            return
        # No usar truncate: un archivo disperso no reserva bloques para ENOSPC.
        fd = open_private(self.reserve, os.O_CREAT | os.O_TRUNC | os.O_WRONLY)
        try:
            with os.fdopen(fd, "wb") as stream:
                block = bytes(min(size, 1024 * 1024))
                remaining = size
                while remaining:
                    written = stream.write(block[:remaining])
                    if not written:
                        raise OSError("RESERVE_WRITE_FAILED")
                    remaining -= written
                stream.flush()
                os.fsync(stream.fileno())
            sync_directory(self.root)
        except BaseException:
            durable_unlink(self.reserve)
            raise
        self._prepared = True

    def release_for_close(self):
        # Sólo esta reserva es descartable. Nunca eliminar audio para hacer espacio.
        durable_unlink(self.reserve)
        self._prepared = False

    @staticmethod
    def _size(root):
        total = 0
        for path in root.rglob("*"):
            if path.is_file() and not path.is_symlink():
                try:
                    total += path.stat().st_size
                except FileNotFoundError:
                    pass
        return total

    def check(self):
        free = self.disk_usage(self.root).free
        wav_root = self.root / "fragments"
        wav_size = self._size(wav_root) if wav_root.exists() else 0
        recording_root = self.root / "recordings"
        recording_size = self._size(recording_root) if recording_root.exists() else 0
        now = self.clock()
        if self._previous is not None:
            tick, size = self._previous
            if now > tick and recording_size >= size:
                # Conservar la mayor tasa observada para no estimar más autonomía al cerrar OBS.
                observed = (recording_size - size) / (now - tick)
                if observed > self._rate:
                    self._rate = observed
                    atomic_write_json(self.rate_path, {"bytes_per_second": self._rate})
        self._previous = (now, recording_size)
        duration, overlap = self.config.chunk_duration, self.config.chunk_overlap
        wav_rate = 32000 * duration / (duration - overlap)
        budget = int(getattr(self.config, "wav_budget_bytes", 5 * 1024**3))
        wav_remaining = max(0, budget - wav_size) / wav_rate
        # Además de la reserva física, dejar margen para al menos un minuto de cierre.
        closing_margin = max(int(getattr(self.config, "min_free_bytes", 100 * 1024**2)),
                             int((wav_rate + self._rate) * 60))
        remaining = min(wav_remaining, max(0, free - closing_margin) / (wav_rate + self._rate))
        must_stop = free <= closing_margin or wav_size >= budget
        critical = float(getattr(self.config, "critical_hours", 1)) * 3600
        warning = float(getattr(self.config, "warning_hours", 4)) * 3600
        code = "DISK_LOW" if must_stop else ("STORAGE_CRITICAL" if remaining < critical else (
            "STORAGE_WARNING" if remaining < warning else ""))
        return {"must_stop": must_stop, "free_bytes": free, "remaining_seconds": int(remaining),
                "operational_code": code, "wav_bytes": wav_size,
                "required_wav_bytes": math.ceil(wav_rate * float(getattr(self.config, "autonomy_hours", 24)) * 3600),
                "recording_bytes_per_second": math.ceil(self._rate), "recording_rate_observed": self._rate > 0, "reserve_ready": self._prepared}
