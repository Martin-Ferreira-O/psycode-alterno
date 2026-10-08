"""Shared segmentation and audio ownership coordinates."""

import numpy as np
from .audio import Chunk, RATE

MAX_SECONDS = 90 * 60
MODELS = {"large": "large-v3"}
SETTINGS = {"language": "es", "task": "transcribe", "beam_size": 5,
            "temperature": 0.0, "vad_filter": True, "word_timestamps": True,
            "condition_on_previous_text": False}


def executor_barrier():
    """Picklable barrier for thread and process executors."""
    return None


class Segmenter:
    """Streaming pause detector. Ownership intervals never overlap.

    100 ms analysis frames, pause >= 800 ms after 15 s, hard cut at 30 s.
    Two seconds of backward acoustic context only after a forced cut.
    """
    def __init__(self):
        self.total = self.start = self.context_start = self.index = 0
        self.silence = 0
        self.pending = np.empty(0, dtype=np.int16)

    def feed(self, pcm: bytes) -> list[Chunk]:
        self.pending = np.concatenate((self.pending, np.frombuffer(pcm, dtype="<i2")))
        chunks = []
        frame_size = RATE // 10
        offset = 0
        while len(self.pending) - offset >= frame_size:
            frame = self.pending[offset:offset + frame_size]
            offset += frame_size
            rms = float(np.sqrt(np.mean((frame.astype(np.float32) / 32768) ** 2)))
            self.total += frame_size
            self.silence = self.silence + frame_size if rms < 0.008 else 0
            length = self.total - self.start
            pause = length >= 15 * RATE and self.silence >= int(.8 * RATE)
            forced = length >= 30 * RATE
            if pause or forced:
                chunks.append(self._cut(forced and not pause))
        self.pending = self.pending[offset:].copy()
        return chunks

    def _cut(self, forced: bool) -> Chunk:
        chunk = Chunk(self.index, self.start, self.total, self.context_start)
        self.index += 1
        self.start = self.total
        self.context_start = max(0, self.start - 2 * RATE) if forced else self.start
        self.silence = 0
        return chunk

    def finish(self) -> list[Chunk]:
        self.total += len(self.pending)
        self.pending = np.empty(0, dtype=np.int16)
        return [self._cut(False)] if self.total > self.start else []
