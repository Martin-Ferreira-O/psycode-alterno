
import hashlib
import io
import json
import os
import subprocess
import threading
import wave

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from uuid import UUID

from psycode_agent.filesystem import (open_private, private_directory, atomic_write_json,
                                      durable_unlink, publish_file, lock_file)
from .config import AgentConfig, state_root
from .pcm_progress import PCMProgressMonitor


SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH = 2
FFMPEG_STOP_TIMEOUT = 2.0


def encode_wav(audio: bytes) -> bytes:
    content = io.BytesIO()
    with wave.open(content, "wb") as wav:
        wav.setnchannels(CHANNELS)
        wav.setsampwidth(SAMPLE_WIDTH)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(audio)
    return content.getvalue()


def save_fragment(
    folder: Path,
    box: str,
    session_id: UUID,
    sequence: int,
    audio: bytes,
    captured_at: datetime,
    temporal: dict | None = None,
):
    """Guarda un WAV y su manifiesto local."""

    if captured_at.tzinfo is None or captured_at.utcoffset() is None:
        raise ValueError("captured_at debe incluir zona horaria")

    if sequence < 0:
        raise ValueError("La secuencia no puede ser negativa")

    private_directory(folder)
    folder = Path(folder)
    filename = f"{sequence:06d}.wav"
    destination = folder / filename
    temporary = folder / f"{filename}.part"
    metadata_path = folder / f"{sequence:06d}.json"
    intent = folder / f"{sequence:06d}.intent"
    wav_bytes = encode_wav(audio)
    metadata = {
        "box": box, "session_id": str(session_id), "sequence": sequence,
        "filename": filename, "checksum_sha256": hashlib.sha256(wav_bytes).hexdigest(),
        "captured_at": captured_at.astimezone(timezone.utc).isoformat(
            timespec="microseconds").replace("+00:00", "Z"),
        "duration_seconds": len(audio) / (SAMPLE_RATE * SAMPLE_WIDTH),
        "status": "pending", "attempts": 0,
    }
    if temporal is not None:
        metadata["temporal"] = temporal
    if metadata_path.exists():
        saved = json.loads(metadata_path.read_text(encoding="utf-8"))
        if any(saved.get(k) != metadata.get(k) for k in
               ("box", "session_id", "sequence", "captured_at", "checksum_sha256", "temporal")):
            raise RuntimeError("LOCAL_PUBLICATION_CONFLICT")
        if destination.exists() and destination.read_bytes() != wav_bytes:
            raise RuntimeError("LOCAL_PUBLICATION_CONFLICT")
        if not destination.exists() and saved.get("status") != "accepted":
            raise RuntimeError("LOCAL_WAV_MISSING")
        return saved
    if intent.exists():
        saved = json.loads(intent.read_text(encoding="utf-8"))["metadata"]
        if saved != metadata:
            raise RuntimeError("LOCAL_PUBLICATION_CONFLICT")
    # Identidad, fechas y checksum existen antes de publicar el WAV.
    atomic_write_json(intent, {"version": 1, "metadata": metadata})
    if destination.exists():
        if destination.read_bytes() != wav_bytes:
            raise RuntimeError("LOCAL_PUBLICATION_CONFLICT")
    else:
        with os.fdopen(open_private(temporary, os.O_CREAT | os.O_TRUNC | os.O_RDWR), "w+b") as stream:
            stream.write(wav_bytes)
            stream.flush()
            os.fsync(stream.fileno())
        publish_file(temporary, destination)
    atomic_write_json(metadata_path, metadata)
    durable_unlink(intent)
    durable_unlink(temporary)
    print(f"Fragmento {sequence}: {metadata['duration_seconds']:.3f} s")
    return metadata


def capture_audio(
    config: AgentConfig,
    seconds: int | None,
    session_id: UUID,
    captured_at_start: datetime,
    stop_event: threading.Event | None = None,
    on_fragment_saved: Callable[[dict], None] | None = None,
    runner=None,
):
    """
    Captura y fragmenta audio RTSP.

    seconds:
        Duración limitada en segundos, o None para captura continua.

    stop_event:
        Permite solicitar una detención externa.

    on_fragment_saved:
        Notifica después de guardar un fragmento completo.

    captured_at_start:
        Referencia temporal de captura y límite inferior para estimar
        el inicio del primer bloque PCM en modo autónomo.
    """

    if seconds is not None and seconds <= 0:
        raise ValueError("La duración debe ser positiva")

    if seconds is None and stop_event is None:
        raise ValueError(
            "La captura continua requiere un stop_event"
        )

    if (
        captured_at_start.tzinfo is None
        or captured_at_start.utcoffset() is None
    ):
        raise ValueError(
            "captured_at_start debe incluir zona horaria"
        )

    session_id = UUID(str(session_id))

    duration = config.chunk_duration
    overlap = config.chunk_overlap

    bytes_per_second = SAMPLE_RATE * SAMPLE_WIDTH

    chunk_size = int(duration * bytes_per_second)

    step_size = int(
        (duration - overlap) * bytes_per_second
    )

    overlap_size = int(overlap * bytes_per_second)

    output = (
        state_root(config)
        / "fragments"
        / str(session_id)
    )

    private_directory(output)

    command = [
        "ffmpeg",
        "-nostdin",
        "-loglevel", "error",
        "-rtsp_transport", "tcp",
        "-i", config.stream_url,
        "-map", "0:a:0",
        "-vn",
        *(
            ["-t", str(seconds)]
            if seconds is not None
            else []
        ),
        "-af", "aresample=async=1000:first_pts=0",
        "-ac", "1",
        "-ar", str(SAMPLE_RATE),
        "-c:a", "pcm_s16le",
        "-f", "s16le",
        "pipe:1",
    ]

    lock_stream = os.fdopen(open_private(output / ".capture.lock", os.O_CREAT | os.O_RDWR), "r+b")
    try:
        lock_file(lock_stream, blocking=False)
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    except BaseException:
        lock_stream.close()
        raise

    capture_finished = threading.Event()
    pcm_monitor = None
    pcm_watcher = None
    if runner is not None:
        pcm_monitor = PCMProgressMonitor(
            stall_timeout=float(getattr(config, "pcm_stall_timeout", 5.0)),
            first_audio_timeout=float(getattr(config, "pcm_first_audio_timeout", 15.0)),
        )
        runner.pcm_progress = pcm_monitor
        runner.pcm_watchdog_fault = None

    def stop_process():
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=FFMPEG_STOP_TIMEOUT)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=FFMPEG_STOP_TIMEOUT)

    def watch_stop_request():
        """Detiene FFmpeg ante una solicitud externa."""

        while not capture_finished.wait(0.1):
            if stop_event is not None and stop_event.is_set():
                stop_process()
                return

    watcher = None

    if stop_event is not None:
        watcher = threading.Thread(
            target=watch_stop_request,
            name="capture-stop-watcher",
            daemon=True,
        )
        watcher.start()

    if pcm_monitor is not None:
        def watch_pcm_progress():
            while not capture_finished.wait(0.2):
                if stop_event is not None and stop_event.is_set():
                    return
                if not pcm_monitor.snapshot()["stalled"]:
                    continue
                runner.pcm_watchdog_fault = "AGENT_PCM_STALLED"
                runner.local_end_reason = "AGENT_INTERRUPTED"
                if stop_event is not None:
                    stop_event.set()
                else:
                    stop_process()
                return

        pcm_watcher = threading.Thread(
            target=watch_pcm_progress,
            name="pcm-progress-watcher",
            daemon=True,
        )
        pcm_watcher.start()

    buffer = bytearray()
    sequence = 0
    received_bytes = 0
    acquisition_base = captured_at_start
    checkpoint = None

    def open_checkpoint():
        from .recovery import CaptureCheckpoint
        return CaptureCheckpoint(output, config.box_id, session_id, sequence,
            fragment_timestamp(sequence), chunk_samples=int(duration * SAMPLE_RATE),
            overlap_samples=int(overlap * SAMPLE_RATE), audio_v2=getattr(config, "audio_v2", False),
            interval=getattr(config, "checkpoint_interval", 1.0))

    def fragment_timestamp(number: int) -> datetime:
        offset = number * (duration - overlap)
        return acquisition_base + timedelta(seconds=offset)

    def publish_fragment(audio: bytes):
        """Guarda y notifica un fragmento."""

        nonlocal sequence

        import shutil
        if shutil.disk_usage(output).free < getattr(config, "min_free_bytes", 0) + len(audio):
            raise RuntimeError("DISK_LOW")
        start = sequence * (duration - overlap) * SAMPLE_RATE
        if runner is not None:
            limits = [x for x in (runner.authorized_end, runner.cut_at) if x is not None]
            if limits:
                final_sample = max(0, int((min(limits)-acquisition_base).total_seconds() * SAMPLE_RATE))
                audio = audio[:max(0, final_sample - start) * 2]
                if len(audio) <= (overlap_size if sequence else 0):
                    return
        temporal = {"session_start_sample": start, "session_end_sample": start + len(audio) // 2,
                    "new_audio_start_sample": start + (overlap * SAMPLE_RATE if sequence else 0),
                    "sample_rate": SAMPLE_RATE, "chunk_samples": duration * SAMPLE_RATE,
                    "overlap_samples": overlap * SAMPLE_RATE}
        extra = {"temporal": temporal} if getattr(config, "audio_v2", False) else {}
        metadata = save_fragment(
            **extra,
            folder=output,
            box=config.box_id,
            session_id=session_id,
            sequence=sequence,
            audio=audio,
            captured_at=fragment_timestamp(sequence),
        )

        if pcm_monitor is not None:
            pcm_monitor.observe_fragment(sequence)

        if on_fragment_saved is not None:
            on_fragment_saved(metadata)

        sequence += 1

    try:
        while True:
            block = process.stdout.read(max(2, int(bytes_per_second * min(1.0, getattr(config, "checkpoint_interval", 1.0))) // 2 * 2))

            if not block:
                break

            block = block[:len(block) - len(block) % SAMPLE_WIDTH]
            if not block:
                continue
            first_block = runner is not None and received_bytes == 0
            if first_block:
                # La lectura entrega un bloque ya acumulado en la salida de FFmpeg.
                acquisition_base = max(captured_at_start, datetime.now(timezone.utc) - timedelta(
                    seconds=len(block) / bytes_per_second,
                ))
            if runner is not None:
                limits = [x for x in (runner.authorized_end, runner.cut_at) if x is not None]
                if limits:
                    max_bytes = max(0, int((min(limits) - acquisition_base).total_seconds() * SAMPLE_RATE)) * 2
                    block = block[:max(0, max_bytes - received_bytes)]
            if first_block and block:
                runner.first_audio_at = acquisition_base
                runner.audio_ready.set()
            received_bytes += len(block)
            if pcm_monitor is not None and block:
                pcm_monitor.observe_pcm(block)
            offset = 0
            # Un read puede cruzar el límite del WAV (p.ej. checkpoints de 0,7 s).
            # Publicar esa frontera antes de persistir muestras de la siguiente secuencia.
            while offset < len(block):
                take = min(chunk_size - len(buffer), len(block) - offset)
                piece = block[offset:offset + take]
                if checkpoint is None:
                    checkpoint = open_checkpoint()
                checkpoint.append(piece)
                buffer.extend(piece)
                offset += take
                if len(buffer) == chunk_size:
                    publish_fragment(bytes(buffer))
                    checkpoint.complete()
                    checkpoint = None
                    del buffer[:step_size]
                    if buffer:
                        checkpoint = open_checkpoint()
                        checkpoint.append(bytes(buffer))

        # Guardar el último fragmento cuando contenga audio nuevo y no solo muestras de solapamiento.
        if buffer and (
            sequence == 0 or len(buffer) > overlap_size
        ):
            publish_fragment(bytes(buffer))
            if checkpoint is not None:
                checkpoint.complete()
                checkpoint = None

        return_code = process.wait()
        if runner is not None and getattr(runner, "pcm_watchdog_fault", None):
            raise RuntimeError(runner.pcm_watchdog_fault)

        if return_code != 0 and not (
            stop_event is not None and stop_event.is_set()
        ):
            raise RuntimeError("FFmpeg terminó con error")

    finally:
        capture_finished.set()
        if checkpoint is not None:
            checkpoint.close()
        lock_stream.close()

        if pcm_watcher is not None:
            pcm_watcher.join(timeout=1.0)

        if watcher is not None:
            watcher.join(timeout=2 * FFMPEG_STOP_TIMEOUT + 1)

        stop_process()

        if process.stdout:
            process.stdout.close()

    print(f"Total de fragmentos: {sequence}")

    return output
