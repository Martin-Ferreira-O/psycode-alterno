
import json
import hashlib
import time
import os
import wave
from pathlib import Path
from uuid import UUID

from psycode_agent.filesystem import private_directory, atomic_write_json, durable_unlink, open_private

class FragmentStoreError(Exception):
    pass


class FragmentStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        private_directory(self.root)
        self.cleanup = {"removed": 0, "failed": 0, "pending": 0, "intervention": 0}

    def _write_metadata(self, path: Path, metadata: dict):
        atomic_write_json(path, metadata)

    def _read_metadata(self, metadata_path: Path):
        try:
            with os.fdopen(open_private(metadata_path, os.O_RDONLY), "r", encoding="utf-8") as file:
                metadata = json.load(file)
        except (OSError, ValueError) as exc:
            from .recovery import preserve_on_storage_failure
            preserve_on_storage_failure(exc)
            raise FragmentStoreError(
                "No se pudo leer el manifiesto"
            ) from exc

        if not isinstance(metadata, dict):
            raise FragmentStoreError("Manifiesto inválido")

        return metadata

    def pending(self):
        fragments = []
        self.cleanup = {"removed": 0, "failed": 0, "pending": 0, "intervention": 0}

        from .recovery import quarantine, validate_identity, _valid_wav
        sessions = {}
        for metadata_path in sorted(self.root.glob("*/*.json")):
            if metadata_path.parent.is_symlink() or metadata_path.parent.name == "quarantine" or (metadata_path.parent / ".quarantined").exists():
                continue
            try:
                metadata = self._read_metadata(metadata_path)
                sequence = metadata.get("sequence")
                validate_identity(metadata, metadata_path.parent, sequence)
                filename = f"{sequence:06d}.wav"
                if metadata_path.name != f"{sequence:06d}.json" or metadata.get("filename") != filename:
                    raise FragmentStoreError("Nombre de fragmento inconsistente")
                if metadata.get("status", "pending") == "accepted":
                    audio_path = metadata_path.parent / filename
                    cleanup = metadata.get("cleanup") or {}
                    try:
                        retry_at = float(cleanup.get("retry_at") or 0)
                    except (TypeError, ValueError):
                        retry_at = 0
                    try:
                        if retry_at > time.time() and not (
                            cleanup.get("state") == "deleted" and not audio_path.exists()
                        ):
                            self.cleanup["pending"] += 1
                            if cleanup.get("attempts", 0) >= 10:
                                self.cleanup["intervention"] += 1
                            continue
                        if audio_path.exists():
                            self._validate_receipt(metadata, metadata.get("receipt", {}), audio_path)
                        self._cleanup_accepted(metadata_path, metadata, audio_path)
                    except (OSError, FragmentStoreError):
                        self._record_cleanup_failure(metadata_path, metadata)
                    continue
                audio_path = metadata_path.parent / filename
                _valid_wav(audio_path, metadata)
                sessions.setdefault(metadata_path.parent, []).append({
                    "metadata_path": metadata_path, "audio_path": audio_path, "metadata": metadata,
                })
            except (FragmentStoreError, ValueError, TypeError, KeyError, OSError, wave.Error, EOFError) as exc:
                from .recovery import preserve_on_storage_failure
                preserve_on_storage_failure(exc)
                quarantine(metadata_path.parent, [metadata_path], "LOCAL_FRAGMENT_INVALID")
                sessions.pop(metadata_path.parent, None)
        fragments = [item for folder, items in sessions.items()
                     if not (folder / ".quarantined").exists() for item in items]
        return sorted(
            fragments,
            key=lambda item: (
                str(item["metadata"].get("session_id", "")),
                item["metadata"]["sequence"],
            ),
        )

    def record_attempt(self, metadata_path: str | Path):
        path = Path(metadata_path)
        metadata = self._read_metadata(path)

        if metadata.get("status") == "accepted":
            raise FragmentStoreError(
                "El fragmento ya fue aceptado"
            )

        metadata["status"] = "pending"
        metadata["attempts"] = metadata.get("attempts", 0) + 1

        self._write_metadata(path, metadata)
        return metadata

    def mark_accepted(
        self,
        metadata_path: str | Path,
        receipt: dict,
    ):
        path = Path(metadata_path)
        metadata = self._read_metadata(path)

        sequence = metadata["sequence"]
        audio_path = path.parent / f"{sequence:06d}.wav"

        self._validate_receipt(metadata, receipt, audio_path)

        metadata["status"] = "accepted"
        metadata["receipt"] = receipt
        metadata["cleanup"] = {"state": "pending", "attempts": 0, "retry_at": 0}

        self._write_metadata(path, metadata)

        self._cleanup_accepted(path, metadata, audio_path)

        return metadata

    def _cleanup_accepted(self, path, metadata, audio_path):
        cleanup = metadata.setdefault("cleanup", {"state": "pending", "attempts": 0, "retry_at": 0})
        if cleanup.get("state") == "deleted" and not audio_path.exists():
            return
        if cleanup.get("retry_at", 0) > time.time():
            self.cleanup["pending"] += 1
            if cleanup.get("attempts", 0) >= 10:
                self.cleanup["intervention"] += 1
            return
        cleanup["attempts"] = cleanup.get("attempts", 0) + 1
        try:
            durable_unlink(audio_path)
            from .filesystem import sync_directory
            sync_directory(audio_path.parent)
            cleanup.update(state="deleted", retry_at=0, error_code="")
            self.cleanup["removed"] += 1
        except OSError:
            self._record_cleanup_failure(path, metadata, increment=False)
            return
        try:
            self._write_metadata(path, metadata)
        except OSError:
            self.cleanup["failed"] += 1

    def _record_cleanup_failure(self, path, metadata, *, increment=True):
        cleanup = metadata.setdefault("cleanup", {"state": "pending", "attempts": 0, "retry_at": 0})
        if increment:
            cleanup["attempts"] = cleanup.get("attempts", 0) + 1
        cleanup.update(state="failed", error_code="LOCAL_DELETE_FAILED",
                       retry_at=time.time() + min(3600, 2 ** min(cleanup["attempts"], 12)))
        self.cleanup["failed"] += 1
        self.cleanup["pending"] += 1
        if cleanup["attempts"] >= 10:
            self.cleanup["intervention"] += 1
        try:
            self._write_metadata(path, metadata)
        except OSError:
            pass

    @staticmethod
    def _validate_receipt(metadata, receipt, audio_path):
        sequence = metadata["sequence"]
        if (
            receipt.get("estado") != "aceptado"
            or receipt.get("box") != metadata["box"]
            or receipt.get("session_id") != metadata["session_id"]
            or receipt.get("secuencia") != sequence
            or receipt.get("formato") != "wav"
            or receipt.get("checksum")
            != metadata["checksum_sha256"]
            or audio_path.is_symlink()
            or not audio_path.is_file()
            or receipt.get("size_bytes") != audio_path.stat().st_size
        ):
            raise FragmentStoreError("La confirmación no coincide con el fragmento")
        with os.fdopen(open_private(audio_path, os.O_RDONLY), "rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != metadata["checksum_sha256"]:
                raise FragmentStoreError("El WAV no coincide con su checksum")


    def recover_session(self, session_id):
        from .recovery import recover_session
        folder = self.root / str(UUID(str(session_id)))
        report = recover_session(folder)
        if (folder / ".quarantined").exists():
            raise FragmentStoreError("LOCAL_SESSION_QUARANTINED")
        return report

    def last_sequence(self, session_id: str | UUID) -> int:
        try:
            session_id = str(UUID(str(session_id)))
        except (ValueError, TypeError, AttributeError) as exc:
            raise FragmentStoreError(
                "Identificador de sesión inválido"
            ) from exc

        folder = self.root / session_id

        if not folder.exists():
            return -1

        if (folder / ".quarantined").exists():
            raise FragmentStoreError("LOCAL_SESSION_QUARANTINED")
        last = -1

        for metadata_path in folder.glob("*.json"):
            metadata = self._read_metadata(metadata_path)

            sequence = metadata.get("sequence")

            if type(sequence) is not int or sequence < 0:
                raise FragmentStoreError(
                    "Secuencia local inválida"
                )

            if metadata.get("session_id") != session_id:
                raise FragmentStoreError(
                    "El manifiesto pertenece a otra sesión"
                )

            if (
                metadata_path.name != f"{sequence:06d}.json"
                or metadata.get("filename") != f"{sequence:06d}.wav"
            ):
                raise FragmentStoreError(
                    "Nombre de fragmento inconsistente"
                )

            last = max(last, sequence)

        return last
