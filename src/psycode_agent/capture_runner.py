
import threading
from pathlib import Path
from uuid import UUID

from datetime import datetime, timedelta, timezone
from time import monotonic

from .audio_chunker import capture_audio
from .backend_client import BackendClient
from .config import AgentConfig, state_root
from .fragment_store import FragmentStore
from .upload_queue import UploadQueue
from .upload_worker import UploadWorker


class CaptureRunner:
    """Coordina captura continua y envío HTTP."""

    def __init__(self, config: AgentConfig):
        self.config = config

        # Debe coincidir con la ruta de audio_chunker.py.
        self.fragments_root = (
            state_root(config) / "fragments"
        )

        self.audio_ready = threading.Event()
        self.capture_finished = threading.Event()
        self.authorization_confirmed = threading.Event()
        self.first_audio_at = None
        self.authorized_end = None
        self.cut_at = None
        self._stop_lock = threading.Lock()
        self.store = FragmentStore(self.fragments_root)
        self.client = BackendClient(config)
        self.queue = UploadQueue(self.store, self.client)
        original_process = self.queue.process_pending
        def confirmed_uploads():
            if not self.authorization_confirmed.is_set():
                return 0
            return original_process()
        self.queue.process_pending = confirmed_uploads
        self.stop_event = threading.Event()
        self.worker = UploadWorker(self.queue)

    def run(
        self,
        session_id: UUID,
        captured_at_start: datetime,
        seconds: int | None = None,
    ) -> Path:
        """Captura audio y envía fragmentos en paralelo."""

        # El audio puede empezar antes del ACK; uploads esperan confirmación.
        if not getattr(self.config, "autonomous", False):
            self.authorization_confirmed.set()
        self.worker.start()

        try:
            extra = {"runner": self} if getattr(self.config, "autonomous", False) else {}
            output = capture_audio(
                **extra,
                config=self.config,
                seconds=seconds,
                session_id=session_id,
                captured_at_start=captured_at_start,
                stop_event=self.stop_event,
                on_fragment_saved=lambda metadata: (
                    self.worker.notify_new_fragment()
                ),
            )
        finally:
            self.capture_finished.set()
            if getattr(self.config, "autonomous", False):
                # El subidor global conserva los pendientes; cerrar captura no espera HTTPS.
                self.worker.stop(timeout=0)
            else:
                self.worker.finish(timeout=20)

        return output

    def diagnostics(self):
        """Estado local observado sin consultar al backend."""
        monitor = getattr(self, "pcm_progress", None)
        progress = monitor.snapshot() if monitor is not None else None

        if self.capture_finished.is_set():
            state = "finished"
        elif self.stop_event.is_set():
            state = "stop_requested"
        elif self.audio_ready.is_set():
            state = "active"
        else:
            state = "waiting_audio"

        return {
            "capture_state": state,
            "authorization_confirmed": self.authorization_confirmed.is_set(),
            "pcm_progress": progress,
            "watchdog_fault": getattr(self, "pcm_watchdog_fault", None),
        }

    def stop(self):
        """Solicita detener la captura."""

        with self._stop_lock:
            if self.cut_at is None:
                if hasattr(self, "capture_started_tick"):
                    elapsed = max(0, monotonic() - self.capture_started_tick)
                    self.cut_at = self.capture_started_at + timedelta(seconds=elapsed)
                else:
                    self.cut_at = datetime.now(timezone.utc)
            self.stop_event.set()
