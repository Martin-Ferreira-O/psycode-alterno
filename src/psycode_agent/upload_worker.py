"""Subidor independiente de la duración y el cierre de la captura."""
import random
import threading
import time

import httpx

from .backend_client import FragmentUploadError
from .fragment_store import FragmentStoreError
from .upload_queue import UploadQueue
from .command_journal import CommandJournal
from .session_state import SessionState
from .config import state_root


class UploadWorker:
    def __init__(self, queue: UploadQueue, interval_seconds: float = 1.0,
                 on_failure=None, connectivity=None):
        if interval_seconds <= 0:
            raise ValueError("El intervalo debe ser positivo")
        self.queue = queue
        self.interval_seconds = interval_seconds
        self.on_failure = on_failure
        self.connectivity = connectivity
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._finish_requested = threading.Event()
        self._thread = None
        self.uploaded = 0
        self.failure = None
        self._consecutive_failures = 0

    def start(self):
        if self._thread is not None:
            raise RuntimeError("El worker ya fue iniciado")
        self._thread = threading.Thread(target=self._run, name="capture-upload-worker", daemon=True)
        self._thread.start()

    def notify_new_fragment(self):
        self._wake_event.set()

    def _sync_local_ends(self):
        self._end_attempted = self._end_network_failed = self._end_storage_failed = False
        client = getattr(self.queue, "client", None)
        config = getattr(client, "config", None)
        if getattr(config, "autonomous", False) is not True:
            return
        sender = getattr(client, "confirm_capture_ended", None)
        if not callable(sender):
            return
        states = SessionState(config)
        journal = CommandJournal(state_root(config), config.box_id)
        for local in states.pending():
            if not journal.start_confirmed(local["session_id"]):
                continue
            try:
                self._end_attempted = True
                detail = {"fault_code": local["fault_code"]} if "fault_code" in local else {}
                receipt = sender(local["session_id"], local["capture_ended_at"],
                    local["final_sequence"], local["reason_code"], **detail)
                if isinstance(receipt, dict):
                    states.mark_received(local["session_id"], receipt, expected=local)
            except (httpx.RequestError, FragmentUploadError):
                self._end_network_failed = True
            except OSError:
                self._end_storage_failed = True
            except Exception:
                # El fin se reenvía con los mismos datos; otras sesiones siguen avanzando.
                continue

    def _run(self):
        while not self._stop_event.is_set():
            finishing_this_pass = self._finish_requested.is_set()
            transient = False
            local_failure = False
            network_failure = False
            try:
                self._sync_local_ends()
                self.uploaded += self.queue.process_pending()
                network_failure = (getattr(self.queue, "transient_failure", False) is True
                    or self._end_network_failed)
                local_failure = self._end_storage_failed
                transient = network_failure or local_failure
                intervention = getattr(self.queue, "intervention_sessions", set())
                self.failure = "UPLOAD_UNAVAILABLE" if transient else (
                    "UPLOAD_INTERVENTION" if intervention else None)
            except FragmentUploadError as exc:
                transient = exc.retryable
                network_failure = True
                self.failure = "UPLOAD_UNAVAILABLE" if transient else "UPLOAD_INTERVENTION"
            except httpx.RequestError:
                transient = network_failure = True
                self.failure = "UPLOAD_UNAVAILABLE"
            except (FragmentStoreError, OSError):
                transient = local_failure = True
                self.failure = "LOCAL_STORAGE_UNAVAILABLE"
            except Exception as exc:
                transient = True
                self.failure = type(exc).__name__
            if self.connectivity is not None:
                try:
                    if local_failure:
                        self.connectivity.record("storage", False, cause="LOCAL_WRITE_FAILED")
                    if network_failure or self._end_attempted or getattr(self.queue, "network_attempted", False) is True:
                        self.connectivity.record("https", not network_failure,
                            cause="CONNECTION_ERROR" if network_failure else "")
                    if self.connectivity.sync():
                        self.connectivity.record("https", True)
                except httpx.RequestError:
                    try:
                        self.connectivity.record("https", False, cause="CONNECTION_ERROR")
                    except Exception:
                        pass
                except Exception:
                    # Los eventos mantienen su outbox; su envío no gobierna el audio.
                    pass
            if finishing_this_pass:
                return
            if transient:
                self._consecutive_failures += 1
                # El jitter completo queda acotado, incluida su última espera.
                ceiling = min(60.0, self.interval_seconds * 2 ** min(self._consecutive_failures, 16))
                delay = random.uniform(ceiling / 2, ceiling)
            else:
                self._consecutive_failures = 0
                delay = self.interval_seconds
            # Un archivo nuevo no elimina el backoff de una red caída.
            if transient:
                deadline = time.monotonic() + delay
                while not self._stop_event.is_set() and not self._finish_requested.is_set():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    self._wake_event.wait(remaining)
                    self._wake_event.clear()
            else:
                self._wake_event.wait(delay)
                self._wake_event.clear()

    def finish(self, timeout: float = 20.0) -> bool:
        """Solicita una pasada final; los pendientes conservan su identidad."""
        self._finish_requested.set()
        self._wake_event.set()
        if self._thread is None:
            return True
        self._thread.join(timeout=timeout)
        return not self._thread.is_alive()

    def stop(self, timeout: float = 10.0) -> bool:
        self._stop_event.set()
        self._wake_event.set()
        if self._thread is None:
            return True
        self._thread.join(timeout=timeout)
        return not self._thread.is_alive()
