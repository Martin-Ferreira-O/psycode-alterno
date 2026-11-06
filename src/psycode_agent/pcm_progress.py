"""Vigilancia del avance de muestras PCM mediante reloj monotónico."""

import threading
import time


class PCMProgressMonitor:
    def __init__(self, stall_timeout=5.0, clock=None, first_audio_timeout=None):
        if stall_timeout <= 0:
            raise ValueError("stall_timeout debe ser positivo")
        self.stall_timeout = stall_timeout
        self.first_audio_timeout = (
            stall_timeout if first_audio_timeout is None else first_audio_timeout
        )
        if self.first_audio_timeout <= 0:
            raise ValueError("first_audio_timeout debe ser positivo")
        self.clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._started_at = self.clock()
        self._last_pcm_at = None
        self._samples = 0
        self._fragment_sequence = None
        self._last_signal = None

    def observe_pcm(self, pcm):
        if len(pcm) % 2:
            raise ValueError("PCM16 requiere muestras completas")
        if not pcm:
            return
        with self._lock:
            self._samples += len(pcm) // 2
            self._last_pcm_at = self.clock()
            self._last_signal = (
                "DIGITAL_SILENCE"
                if not any(pcm)
                else "PCM_SIGNAL"
            )

    def observe_fragment(self, sequence):
        with self._lock:
            if (self._fragment_sequence is not None
                    and sequence <= self._fragment_sequence):
                raise ValueError("Secuencia no progresiva")
            self._fragment_sequence = sequence

    def snapshot(self):
        with self._lock:
            now = self.clock()
            reference = (
                self._last_pcm_at
                if self._last_pcm_at is not None
                else self._started_at
            )
            age = max(0.0, now - reference)
            timeout = (
                self.first_audio_timeout
                if self._last_pcm_at is None
                else self.stall_timeout
            )
            stalled = age >= timeout

            if stalled:
                state = "PCM_STALLED"
            elif self._last_pcm_at is None:
                state = "WAITING_PCM"
            else:
                state = self._last_signal

            return {
                "state": state,
                "stalled": stalled,
                "samples_received": self._samples,
                "last_fragment_sequence": self._fragment_sequence,
                "last_pcm_age_seconds": age,
                "last_signal": self._last_signal,
            }
