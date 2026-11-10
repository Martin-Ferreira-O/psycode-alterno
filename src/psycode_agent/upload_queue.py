"""Cola persistente: cada sesión conserva su orden sin bloquear las demás."""
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .backend_client import BackendClient, FragmentUploadError
from .command_journal import CommandJournal
from .config import state_root
from .filesystem import open_private, lock_file
from .fragment_store import FragmentStore, FragmentStoreError


def _audio_v2_ready_at(metadata: dict) -> datetime:
    temporal = metadata["temporal"]
    try:
        captured_at = datetime.fromisoformat(metadata["captured_at"])
        samples = temporal["session_end_sample"] - temporal["session_start_sample"]
        sample_rate = temporal["sample_rate"]
        if captured_at.utcoffset() is None or samples <= 0 or sample_rate <= 0:
            raise ValueError
        # Margen breve antes de que el servidor evalúe el fin del intervalo.
        return captured_at + timedelta(seconds=samples / sample_rate, milliseconds=200)
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise FragmentStoreError("Intervalo de audio v2 inválido") from exc


class UploadQueue:
    def __init__(self, store: FragmentStore, client: BackendClient):
        self.store = store
        self.client = client
        self.transient_failure = False
        self.intervention_sessions = set()
        self.last_error_code = ""
        self.network_attempted = False

    def process_pending(self) -> int:
        # También protege al subidor global frente al de una captura.
        if not isinstance(self.store, FragmentStore):
            return self._process_pending()
        fd = open_private(self.store.root / "upload.lock", os.O_CREAT | os.O_RDWR)
        with os.fdopen(fd, "r+b") as stream:
            try:
                lock_file(stream, blocking=False)
            except OSError:
                return 0
            return self._process_pending()

    def _process_pending(self) -> int:
        uploaded = 0
        confirmed_sessions = {}
        blocked_sessions = set()
        self.transient_failure = False
        self.intervention_sessions = set()
        self.last_error_code = ""
        self.network_attempted = False
        config = self.client.config
        journal = (CommandJournal(state_root(config), config.box_id)
                   if getattr(config, "autonomous", False) is True else None)

        for fragment in self.store.pending():
            metadata_path = Path(fragment["metadata_path"])
            audio_path = Path(fragment["audio_path"])
            metadata = fragment["metadata"]
            required = ("box", "session_id", "sequence", "checksum_sha256", "captured_at")
            if any(field not in metadata for field in required):
                raise FragmentStoreError("Fragmento con metadatos incompletos")
            if metadata["box"] != config.box_id:
                raise FragmentStoreError("El fragmento pertenece a otro box")
            session_id = metadata["session_id"]
            if session_id in blocked_sessions:
                continue
            if journal is not None:
                if session_id not in confirmed_sessions:
                    confirmed_sessions[session_id] = journal.start_confirmed(session_id)
                if not confirmed_sessions[session_id]:
                    continue
            if "temporal" in metadata and getattr(config, "audio_v2", False) is not True:
                # Negociación pendiente tras reinicio o servidor compatible sólo con v1.
                blocked_sessions.add(session_id)
                continue
            if metadata.get("operational_status") == "intervention":
                self.intervention_sessions.add(session_id)
                blocked_sessions.add(session_id)
                continue

            try:
                extra = {"temporal": metadata["temporal"]} if "temporal" in metadata else {}
                if extra and _audio_v2_ready_at(metadata) > datetime.now(timezone.utc):
                    # Reconsiderar en la próxima pasada sin bloquear otras sesiones.
                    blocked_sessions.add(session_id)
                    continue
                # MAX_RETRIES limita una solicitud, nunca la vida de un pendiente.
                self.store.record_attempt(metadata_path)
                self.network_attempted = True
                receipt = self.client.upload_fragment(
                    **extra, file_path=audio_path, session_id=session_id,
                    sequence=metadata["sequence"], captured_at=metadata["captured_at"],
                    checksum=metadata["checksum_sha256"],
                )
                self.store.mark_accepted(metadata_path, receipt)
            except FragmentUploadError as exc:
                blocked_sessions.add(session_id)
                if exc.retryable:
                    self.transient_failure = True
                    self.last_error_code = "UPLOAD_UNAVAILABLE"
                else:
                    updated = self.store._read_metadata(metadata_path)
                    updated["operational_status"] = "intervention"
                    self.store._write_metadata(metadata_path, updated)
                    self.intervention_sessions.add(session_id)
                continue
            except FragmentStoreError:
                # Un intervalo o recibo inválido conserva bytes y aísla la sesión.
                updated = self.store._read_metadata(metadata_path)
                updated["operational_status"] = "intervention"
                self.store._write_metadata(metadata_path, updated)
                blocked_sessions.add(session_id)
                self.intervention_sessions.add(session_id)
                self.last_error_code = "LOCAL_FRAGMENT_INVALID"
                continue
            uploaded += 1
        return uploaded
