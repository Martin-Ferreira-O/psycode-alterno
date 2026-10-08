"""Generate a small tone-only transport test. No speech or clinical labels."""
import argparse
from fractions import Fraction
from pathlib import Path
import av
import numpy as np


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.suffix != ".mkv" or args.output.exists():
        parser.error("Elige un destino .mkv nuevo")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with av.open(str(args.output), "w", format="matroska") as container:
        video = container.add_stream("ffv1", rate=1)
        video.width = video.height = 32
        video.pix_fmt = "yuv420p"
        audio = container.add_stream("pcm_s16le", rate=16000)
        audio.layout = "mono"
        for second in range(3):
            frame = av.VideoFrame.from_ndarray(np.full((32, 32, 3), 80, dtype=np.uint8), format="rgb24")
            frame.pts, frame.time_base = second, Fraction(1, 1)
            for packet in video.encode(frame): container.mux(packet)
            tone = (1000 * np.sin(2 * np.pi * 440 * np.arange(16000) / 16000)).astype(np.int16)
            sound = av.AudioFrame.from_ndarray(tone.reshape(1, -1), format="s16", layout="mono")
            sound.sample_rate = 16000
            sound.pts, sound.time_base = second * 16000, Fraction(1, 16000)
            for packet in audio.encode(sound): container.mux(packet)
        for stream in (video, audio):
            for packet in stream.encode(None): container.mux(packet)
    print("Video sintético de transporte generado; no contiene voz ni permite medir clasificación.")


if __name__ == "__main__":
    main()
