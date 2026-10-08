"""Bounded, local decoding of uploaded video; no model or provider dependencies."""
from pathlib import Path

import av

from .audio import RATE

VIDEO_FORMATS = {".mp4": "mov", ".mov": "mov", ".m4v": "mov",
                 ".webm": "matroska", ".mkv": "matroska", ".avi": "avi"}
MAX_VIDEO_BYTES = 2 * 1024 ** 3


class VideoError(ValueError):
    pass


def pcm_packets(path: Path, suffix: str, max_seconds: int):
    """Yield <=1 s PCM packets, preserving audio offsets on the video timeline.

    Force a supported demuxer: an uploaded playlist must never cause the decoder
    to open URLs or arbitrary referenced files. Only the first audio track is used.
    """
    with av.open(str(path), format=VIDEO_FORMATS[suffix],
                 options={"protocol_whitelist": "file", "enable_drefs": "0"}) as container:
        if container.duration and container.duration / av.time_base > max_seconds:
            raise VideoError("El video supera el límite de 90 minutos.")
        if not container.streams.audio:
            raise VideoError("El video no contiene una pista de audio.")
        stream = container.streams.audio[0]
        origin = (container.start_time or 0) / av.time_base
        resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
        samples = 0

        def converted_packets(frame):
            nonlocal samples
            data = frame.to_ndarray().astype("<i2", copy=False).tobytes()
            position = round((float(frame.pts * frame.time_base) - origin) * RATE) if frame.pts is not None else samples
            # Fill timestamp gaps and remove preroll/overlap so seeking uses video time.
            if position < samples:
                data = data[min(len(data), (samples - position) * 2):]
            while position > samples:
                gap = min(RATE, position - samples)
                if samples + gap > max_seconds * RATE:
                    raise VideoError("El video supera el límite de 90 minutos.")
                samples += gap
                yield b"\0\0" * gap
            for offset in range(0, len(data), RATE * 2):
                packet = data[offset:offset + RATE * 2]
                if samples + len(packet) // 2 > max_seconds * RATE:
                    raise VideoError("El video supera el límite de 90 minutos.")
                samples += len(packet) // 2
                yield packet

        for frame in container.decode(stream):
            for converted in resampler.resample(frame):
                yield from converted_packets(converted)
        for converted in resampler.resample(None):
            yield from converted_packets(converted)
        if not samples:
            raise VideoError("La pista de audio está vacía.")


def next_packet(iterator):
    # StopIteration cannot cross an asyncio Future boundary.
    return next(iterator, None)
