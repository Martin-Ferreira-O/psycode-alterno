
import hashlib
import io
import json
import math
import os
import threading
import time
import wave

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from uuid import UUID

from psycode_agent.filesystem import (open_private, private_directory, atomic_write_json,
                                      durable_unlink, publish_file, lock_file)
from .config import AgentConfig, state_root
from .local_recordings import session_recording
from .pcm_progress import PCMProgressMonitor


from .microphone import (
    BLOCK_FRAMES, CHANNELS, DISCONTINUITY_EXIT_CODE, INPUT_OVERFLOW_EXIT_CODE,
    INPUT_UNDERFLOW_EXIT_CODE, PCM_HEADER, PCM_QUEUE_FULL_EXIT_CODE, SAMPLE_RATE,
    SAMPLE_WIDTH, close_worker, open_worker,
)

_DISCONTINUITY_CAUSES = {
    DISCONTINUITY_EXIT_CODE: "WORKER_DISCONTINUITY",
    INPUT_OVERFLOW_EXIT_CODE: "PORTAUDIO_INPUT_OVERFLOW",
    INPUT_UNDERFLOW_EXIT_CODE: "PORTAUDIO_INPUT_UNDERFLOW",
    PCM_QUEUE_FULL_EXIT_CODE: "PCM_QUEUE_FULL",
}


class MicrophoneCaptureError(RuntimeError):
    """Una interrupción del micrófono o del transporte PCM local."""

    def __init__(self, code, *, detail=None):
        super().__init__(code)
        self.detail = detail


def read_pcm(stream):
    header = stream.read(PCM_HEADER.size)
    if not header:
        return None
    if len(header) != PCM_HEADER.size:
        raise MicrophoneCaptureError("MICROPHONE_CAPTURE_FAILED")
    tick, size = PCM_HEADER.unpack(header)
    if not math.isfinite(tick) or not 0 < size <= BLOCK_FRAMES * SAMPLE_WIDTH or size % SAMPLE_WIDTH:
        raise MicrophoneCaptureError("MICROPHONE_CAPTURE_FAILED")
    pcm = stream.read(size)
    if len(pcm) != size:
        raise MicrophoneCaptureError("MICROPHONE_CAPTURE_FAILED")
    return tick, pcm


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
    Captura y fragmenta audio PCM del micrófono local.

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

    root = state_root(config)
    recording = session_recording(root, session_id, getattr(config, "min_free_bytes", 0))
    deadline = getattr(runner, "capture_deadline", None)
    capture_tick = getattr(runner, "capture_started_tick", time.monotonic())
    limit_bytes = seconds * bytes_per_second if seconds is not None else None

    lock_stream = os.fdopen(open_private(output / ".capture.lock", os.O_CREAT | os.O_RDWR), "r+b")
    try:
        lock_file(lock_stream, blocking=False)
        try:
            process = open_worker(config, root, getattr(runner, "capture_command_id", None), session_id, deadline,
                                  clock=getattr(runner, "capture_clock", None))
        except OSError as exc:
            raise MicrophoneCaptureError("MICROPHONE_CAPTURE_FAILED") from exc
    except BaseException:
        lock_stream.close()
        raise

    capture_finished = threading.Event()
    close_lock = threading.Lock()
    return_code = None
    watchdog_fault = None
    pcm_monitor = PCMProgressMonitor(
        stall_timeout=float(getattr(config, "pcm_stall_timeout", 5.0)),
        first_audio_timeout=float(getattr(config, "pcm_first_audio_timeout", 15.0)),
    )
    if runner is not None:
        runner.pcm_progress = pcm_monitor
        runner.pcm_watchdog_fault = None

    def stop_process():
        nonlocal return_code
        with close_lock:
            if return_code is None:
                return_code = close_worker(process)
            return return_code

    def stop_requested():
        return stop_event is not None and stop_event.is_set()

    def watch_capture():
        nonlocal watchdog_fault
        # Cerrar el micrófono aunque el hilo principal esté escribiendo a disco.
        while not capture_finished.wait(0.05):
            if stop_requested() or (deadline is not None and time.monotonic() >= deadline):
                break
            progress = pcm_monitor.snapshot()
            if progress["stalled"]:
                watchdog_fault = ("MICROPHONE_NO_AUDIO" if not progress["samples_received"]
                                  else "AGENT_PCM_STALLED")
                if runner is not None:
                    runner.pcm_watchdog_fault = watchdog_fault
                if stop_event is not None:
                    stop_event.set()
                break
        if not capture_finished.is_set():
            stop_process()

    watcher = threading.Thread(target=watch_capture, name="microphone-watch", daemon=True)
    watcher.start()

    buffer = bytearray()
    sequence = 0
    received_bytes = 0
    acquisition_base = captured_at_start
    acquisition_end = None
    stream_fault = None
    fault_detail = None
    reached_eof = False
    checkpoint = None
    checkpoint_bytes = 0
    checkpoint_interval = getattr(config, "checkpoint_interval", 1.0)
    checkpoint_batch_bytes = int(SAMPLE_RATE * min(0.25, max(0.01, checkpoint_interval))) * SAMPLE_WIDTH
    timings = {}
    max_pcm_lag_ms = 0.0

    def observe_timing(stage, started):
        elapsed_ms = (time.perf_counter() - started) * 1000
        count, total_ms, max_ms = timings.get(stage, (0, 0.0, 0.0))
        timings[stage] = (count + 1, total_ms + elapsed_ms, max(max_ms, elapsed_ms))

    def timed(stage, operation, *args):
        started = time.perf_counter()
        result = operation(*args)
        observe_timing(stage, started)
        return result

    def open_checkpoint():
        nonlocal checkpoint_bytes
        from .recovery import CaptureCheckpoint
        checkpoint_bytes = 0
        return CaptureCheckpoint(output, config.box_id, session_id, sequence,
            fragment_timestamp(sequence), chunk_samples=int(duration * SAMPLE_RATE),
            overlap_samples=int(overlap * SAMPLE_RATE),
            interval=checkpoint_interval)

    def flush_checkpoint(*, final=False):
        nonlocal checkpoint_bytes
        pending_bytes = len(buffer) - checkpoint_bytes
        write_bytes = pending_bytes if final else pending_bytes // checkpoint_batch_bytes * checkpoint_batch_bytes
        if write_bytes:
            end = checkpoint_bytes + write_bytes
            timed("checkpoint_append", checkpoint.append, buffer[checkpoint_bytes:end])
            checkpoint_bytes = end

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
        captured_at = fragment_timestamp(sequence)
        metadata = save_fragment(
            temporal=temporal,
            folder=output,
            box=config.box_id,
            session_id=session_id,
            sequence=sequence,
            audio=audio,
            captured_at=captured_at,
        )

        pcm_monitor.observe_fragment(sequence)

        if on_fragment_saved is not None:
            on_fragment_saved(metadata)

        if recording is not None:
            recording.append(audio, overlap_size if sequence else 0, captured_at)

        sequence += 1

    try:
        while True:
            try:
                packet = read_pcm(process.stdout)
            except (MicrophoneCaptureError, OSError):
                if not stop_requested() and (deadline is None or time.monotonic() < deadline):
                    stream_fault = "MICROPHONE_CAPTURE_FAILED"
                break
            if packet is None:
                reached_eof = True
                break
            processing_started = time.perf_counter()
            tick, block = packet
            first_block = received_bytes == 0
            if acquisition_end is not None and tick > acquisition_end + 0.35:
                # No comprimir una pausa en una línea de tiempo PCM continua.
                # Publicar el parcial anterior al salto y cerrar esta sesión.
                if not stop_requested() and (deadline is None or time.monotonic() < deadline):
                    stream_fault = "MICROPHONE_DISCONTINUITY"
                    fault_detail = {
                        "cause": "PCM_TIMESTAMP_GAP",
                        "gap_ms": round((tick - acquisition_end) * 1000, 3),
                    }
                break
            packet_end = tick + len(block) / (2 * SAMPLE_RATE)
            max_pcm_lag_ms = max(max_pcm_lag_ms, (time.monotonic() - packet_end) * 1000)
            acquisition_end = max(packet_end, acquisition_end) if acquisition_end is not None else packet_end
            if first_block:
                acquisition_base = captured_at_start + timedelta(seconds=max(0, tick - capture_tick))
            if limit_bytes is not None:
                block = block[:max(0, limit_bytes - received_bytes)]
            if runner is not None:
                limits = [x for x in (runner.authorized_end, runner.cut_at) if x is not None]
                if limits:
                    max_bytes = max(0, int((min(limits) - acquisition_base).total_seconds() * SAMPLE_RATE)) * 2
                    block = block[:max(0, max_bytes - received_bytes)]
            if runner is not None and first_block and block:
                runner.first_audio_at = acquisition_base
                runner.audio_ready.set()
            received_bytes += len(block)
            pcm_monitor.observe_pcm(block)
            offset = 0
            # Un read puede cruzar el límite del WAV (p.ej. checkpoints de 0,7 s).
            # Publicar esa frontera antes de persistir muestras de la siguiente secuencia.
            while offset < len(block):
                take = min(chunk_size - len(buffer), len(block) - offset)
                piece = block[offset:offset + take]
                if checkpoint is None:
                    checkpoint = timed("checkpoint_open", open_checkpoint)
                buffer.extend(piece)
                offset += take
                if len(buffer) == chunk_size:
                    flush_checkpoint(final=True)
                    timed("fragment_publish", publish_fragment, bytes(buffer))
                    timed("checkpoint_complete", checkpoint.complete)
                    checkpoint = None
                    del buffer[:step_size]
                    if buffer:
                        checkpoint = timed("checkpoint_open", open_checkpoint)
                if checkpoint is not None:
                    flush_checkpoint()

            observe_timing("packet_processing", processing_started)

            if limit_bytes is not None and received_bytes >= limit_bytes:
                break

        # Registrar el motivo antes de que el cierre o la escritura del parcial
        # crucen el plazo autorizado. Un EOF normal solo se espera al detenerse.
        within_window = deadline is None or time.monotonic() < deadline
        unexpected_eof = reached_eof and not stop_requested() and within_window
        capture_finished.set()
        exit_code = stop_process()
        if unexpected_eof:
            if exit_code in _DISCONTINUITY_CAUSES:
                stream_fault = "MICROPHONE_DISCONTINUITY"
                fault_detail = {"cause": _DISCONTINUITY_CAUSES[exit_code]}
                if exit_code == PCM_QUEUE_FULL_EXIT_CODE:
                    # Excluir el guardado del parcial tras el cierre del micrófono.
                    fault_detail["max_pcm_lag_ms"] = round(max_pcm_lag_ms, 3)
                    fault_detail["timings_ms"] = {
                        stage: {"count": count, "avg": round(total / count, 3), "max": round(peak, 3)}
                        for stage, (count, total, peak) in timings.items()
                    }
            elif exit_code != 0 or (deadline is not None and seconds is None):
                stream_fault = "MICROPHONE_CAPTURE_FAILED"

        # Guardar el último fragmento cuando contenga audio nuevo.
        if buffer and (sequence == 0 or len(buffer) > overlap_size):
            flush_checkpoint(final=True)
            publish_fragment(bytes(buffer))
            if checkpoint is not None:
                checkpoint.complete()
                checkpoint = None

        if stream_fault or watchdog_fault:
            raise MicrophoneCaptureError(stream_fault or watchdog_fault, detail=fault_detail)
        if (runner is not None and deadline is not None and time.monotonic() >= deadline
                and not getattr(runner, "local_end_reason", None)):
            runner.local_end_reason = "AUTHORIZATION_ENDED"
        if exit_code != 0 and within_window and not stop_requested():
            raise MicrophoneCaptureError("MICROPHONE_CAPTURE_FAILED")
        if received_bytes == 0 and within_window and not stop_requested():
            raise MicrophoneCaptureError("MICROPHONE_NO_AUDIO")

    finally:
        capture_finished.set()
        try:
            stop_process()
        finally:
            process.stdout.close()
            if checkpoint is not None:
                checkpoint.close()
            lock_stream.close()
            watcher.join(timeout=0.2)
            if recording is not None:
                recording.finish()

    print(f"Total de fragmentos: {sequence}")

    return output
