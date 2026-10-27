"""Inventario y retención explícita de la copia completa que crea OBS."""
import time
from .config import state_root
from .filesystem import private_directory

def inventory(config, cleanup=False):
    root = state_root(config) / "recordings"
    private_directory(root)
    entries = []
    for p in root.glob("*"):
        if p.is_file() and not p.is_symlink():
            age = time.time() - p.stat().st_mtime
            entries.append({"name": p.name, "size": p.stat().st_size, "expired": age > config.recording_retention_days * 86400})
            if cleanup and age > config.recording_retention_days * 86400:
                p.unlink()
    return entries
