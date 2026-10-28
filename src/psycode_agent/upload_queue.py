
from pathlib import Path
import os
from .filesystem import open_private, lock_file

from .backend_client import BackendClient, FragmentUploadError
from .fragment_store import FragmentStore, FragmentStoreError
from .command_journal import CommandJournal
from .config import state_root


class UploadQueue:
    """Coordina el envío de fragmentos pendientes a SCRUM-73."""

    def __init__(
        self,
        store: FragmentStore,
        client: BackendClient,
    ):
        self.store = store
        self.client = client

    def process_pending(self) -> int:
        # El proceso autónomo y un runner pueden despertar el envío a la vez.
        # Nunca incrementar intentos ni borrar manifiestos concurrentemente.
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
        """Procesa los fragmentos pendientes en orden."""

        uploaded = 0
        confirmed_sessions = {}
        config = self.client.config
        journal = (CommandJournal(state_root(config), config.box_id)
                   if getattr(config, "autonomous", False) is True else None)

        for fragment in self.store.pending():
            metadata_path = Path(fragment["metadata_path"])
            audio_path = Path(fragment["audio_path"])
            metadata = fragment["metadata"]

            required_fields = (
                "box",
                "session_id",
                "sequence",
                "checksum_sha256",
                "captured_at",
            )

            if any(
                field not in metadata
                for field in required_fields
            ):
                raise FragmentStoreError(
                    "Fragmento con metadatos incompletos"
                )

            if metadata["box"] != self.client.config.box_id:
                raise FragmentStoreError(
                    "El fragmento pertenece a otro box"
                )

            if journal is not None:
                session_id = metadata["session_id"]
                if session_id not in confirmed_sessions:
                    confirmed_sessions[session_id] = journal.start_confirmed(session_id)
                if not confirmed_sessions[session_id]:
                    # No consumir intentos ni alterar audio mientras se espera el ACK.
                    # Rige para el runtime, CaptureRunner y recuperación manual.
                    continue

            limit = getattr(self.client.config, "max_retries", None)
            if metadata.get("operational_status") == "intervention" or (isinstance(limit, int) and metadata.get("attempts", 0) >= limit):
                raise FragmentUploadError("UPLOAD_INTERVENTION")
            self.store.record_attempt(metadata_path)

            try:
                extra = {"temporal": metadata["temporal"]} if "temporal" in metadata else {}
                receipt = self.client.upload_fragment(
                    **extra,
                    file_path=audio_path,
                    session_id=metadata["session_id"],
                    sequence=metadata["sequence"],
                    captured_at=metadata["captured_at"],
                    checksum=metadata["checksum_sha256"],
                )
            except FragmentUploadError as exc:
                if not exc.retryable:
                    updated = self.store._read_metadata(metadata_path)
                    updated["operational_status"] = "intervention"
                    self.store._write_metadata(metadata_path, updated)
                raise


            self.store.mark_accepted(
                metadata_path,
                receipt,
            )

            uploaded += 1

        return uploaded
