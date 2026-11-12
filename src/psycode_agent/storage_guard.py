"""Autonomía estimada y reserva física, separada de WAV pendientes."""
import os
import math
import shutil

from .config import state_root
from .filesystem import open_private, private_directory, sync_directory, durable_unlink


class StorageGuard:
    def __init__(self, config, *, disk_usage=None):
        self.config = config
        self.root = state_root(config)
        self.reserve = self.root / "close-reserve.bin"
        self.disk_usage = disk_usage or shutil.disk_usage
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
        duration, overlap = self.config.chunk_duration, self.config.chunk_overlap
        wav_rate = 32000 * duration / (duration - overlap)
        budget = int(getattr(self.config, "wav_budget_bytes", 5 * 1024**3))
        wav_remaining = max(0, budget - wav_size) / wav_rate
        # Además de la reserva física, dejar margen para al menos un minuto de cierre.
        closing_margin = max(int(getattr(self.config, "min_free_bytes", 100 * 1024**2)),
                             int(wav_rate * 60))
        remaining = min(wav_remaining, max(0, free - closing_margin) / wav_rate)
        must_stop = free <= closing_margin or wav_size >= budget
        critical = float(getattr(self.config, "critical_hours", 1)) * 3600
        warning = float(getattr(self.config, "warning_hours", 4)) * 3600
        code = "DISK_LOW" if must_stop else ("STORAGE_CRITICAL" if remaining < critical else (
            "STORAGE_WARNING" if remaining < warning else ""))
        return {"must_stop": must_stop, "free_bytes": free, "remaining_seconds": int(remaining),
                "operational_code": code, "wav_bytes": wav_size,
                "required_wav_bytes": math.ceil(wav_rate * float(getattr(self.config, "autonomy_hours", 24)) * 3600),
                "reserve_ready": self._prepared}
