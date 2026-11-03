"""Recuperación local sin autorización nueva ni tiempos inferidos del filesystem."""
import hashlib
import errno
import io
import json
import os
import wave
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from uuid import UUID

from .filesystem import (atomic_write_json, durable_replace, durable_unlink,
                         lock_file, open_private, private_directory, publish_file)


@contextmanager
def session_lock(folder, *, blocking=False):
    private_directory(folder)
    fd = open_private(Path(folder) / ".capture.lock", os.O_CREAT | os.O_RDWR)
    with os.fdopen(fd, "r+b") as stream:
        lock_file(stream, blocking=blocking)
        yield


def read_json(path):
    with os.fdopen(open_private(path, os.O_RDONLY), "r", encoding="utf-8") as stream:
        value = json.load(stream)
    if not isinstance(value, dict):
        raise ValueError("LOCAL_STATE_INVALID")
    return value


def validate_identity(metadata, folder, sequence):
    if (str(UUID(metadata["session_id"])) != Path(folder).name
            or metadata["box"] not in {f"box-{n}" for n in range(3, 8)}
            or type(sequence) is not int or sequence < 0
            or metadata["sequence"] != sequence):
        raise ValueError("LOCAL_IDENTITY_INVALID")
    instant = datetime.fromisoformat(metadata["captured_at"].replace("Z", "+00:00"))
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError("LOCAL_TIMESTAMP_INVALID")


def quarantine(folder, paths, code="LOCAL_STATE_INVALID", *, block=True):
    """Conservar evidencia y marcar solo esta sesión como no finalizable."""
    folder = Path(folder)
    target = folder / "quarantine"
    private_directory(target)
    for source in paths:
        source = Path(source)
        if not source.exists() or source.parent != folder:
            continue
        destination = target / source.name
        counter = 0
        while destination.exists():
            counter += 1
            destination = target / (source.name + f".{counter}")
        durable_replace(source, destination)
    if block:
        atomic_write_json(folder / ".quarantined", {"code": code})


class CaptureCheckpoint:
    """PCM aún no publicado; identidad previa a muestras y commit <= un segundo."""
    def __init__(self, folder, box, session_id, sequence, captured_at, *,
                 chunk_samples, overlap_samples, audio_v2, interval=1.0):
        self.folder = Path(folder)
        self.state_path = self.folder / f".{sequence:06d}.checkpoint"
        self.pcm_path = self.folder / f".{sequence:06d}.pcm"
        self.state = {
            "version": 1, "box": box, "session_id": str(session_id),
            "sequence": sequence, "captured_at": captured_at.isoformat(),
            "chunk_samples": chunk_samples, "overlap_samples": overlap_samples,
            "audio_v2": bool(audio_v2), "persisted_bytes": 0,
            "checksum_sha256": hashlib.sha256(b"").hexdigest(),
        }
        if self.state_path.exists() or self.pcm_path.exists():
            raise RuntimeError("CAPTURE_RECOVERY_REQUIRED")
        # La identidad durable existe antes del primer byte PCM.
        atomic_write_json(self.state_path, self.state)
        self.stream = os.fdopen(open_private(self.pcm_path, os.O_CREAT | os.O_EXCL | os.O_RDWR), "w+b")
        self.digest = hashlib.sha256()
        self.block_size = max(2, int(32000 * min(1.0, max(.01, interval))) // 2 * 2)

    def append(self, audio):
        for offset in range(0, len(audio), self.block_size):
            block = audio[offset:offset + self.block_size]
            self.stream.write(block)
            self.stream.flush()
            os.fsync(self.stream.fileno())
            self.digest.update(block)
            self.state["persisted_bytes"] += len(block)
            self.state["checksum_sha256"] = self.digest.hexdigest()
            atomic_write_json(self.state_path, self.state)

    def close(self):
        if not self.stream.closed:
            self.stream.close()

    def complete(self):
        self.close()
        # Si cae entre bajas, manifiesto publicado prevalece al recuperar.
        durable_unlink(self.state_path)
        durable_unlink(self.pcm_path)


def _valid_wav(path, metadata):
    with os.fdopen(open_private(path, os.O_RDONLY), "rb") as stream:
        content = stream.read()
    if hashlib.sha256(content).hexdigest() != metadata["checksum_sha256"]:
        raise ValueError("LOCAL_CHECKSUM_INVALID")
    with wave.open(io.BytesIO(content), "rb") as audio:
        if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, 16000):
            raise ValueError("LOCAL_WAV_INVALID")
        if len(audio.readframes(audio.getnframes())) != audio.getnframes() * 2:
            raise ValueError("LOCAL_WAV_INCOMPLETE")
    return content


def _recover_intent(folder, path):
    intent = read_json(path)
    metadata = intent["metadata"]
    seq = metadata["sequence"]
    validate_identity(metadata, folder, seq)
    if path.name != f"{seq:06d}.intent":
        raise ValueError("LOCAL_INTENT_INVALID")
    wav = folder / f"{seq:06d}.wav"
    part = folder / f"{seq:06d}.wav.part"
    manifest = folder / f"{seq:06d}.json"
    if manifest.exists():
        saved = read_json(manifest)
        if any(saved.get(k) != metadata.get(k) for k in
               ("box", "session_id", "sequence", "captured_at", "checksum_sha256", "temporal")):
            raise ValueError("LOCAL_PUBLICATION_CONFLICT")
        # Un WAV aceptado puede haber sido retirado tras el recibo durable.
        if wav.exists():
            _valid_wav(wav, metadata)
        elif saved.get("status") != "accepted":
            raise ValueError("LOCAL_WAV_MISSING")
    else:
        if not wav.exists():
            try:
                _valid_wav(part, metadata)
            except (ValueError, FileNotFoundError, wave.Error, EOFError):
                if (folder / f".{seq:06d}.checkpoint").exists():
                    # El checkpoint original reconstruye la publicación aún no visible.
                    return 0
                raise
            publish_file(part, wav)
        else:
            _valid_wav(wav, metadata)
        atomic_write_json(manifest, metadata)
    durable_unlink(path)
    durable_unlink(part)
    return 1


def _recover_checkpoint(folder, path):
    state = read_json(path)
    seq = state["sequence"]
    validate_identity(state, folder, seq)
    if path.name != f".{seq:06d}.checkpoint" or state.get("version") != 1:
        raise ValueError("LOCAL_CHECKPOINT_INVALID")
    pcm = folder / f".{seq:06d}.pcm"
    manifest = folder / f"{seq:06d}.json"
    if manifest.exists():
        # Validar evidencia durable antes de retirar el único checkpoint original.
        existing = read_json(manifest)
        validate_identity(existing, folder, seq)
        if (any(existing.get(k) != state.get(k) for k in ("box", "session_id"))
                or datetime.fromisoformat(existing["captured_at"].replace("Z", "+00:00"))
                   != datetime.fromisoformat(state["captured_at"].replace("Z", "+00:00"))):
            raise ValueError("LOCAL_PUBLICATION_CONFLICT")
        wav = folder / existing["filename"]
        if wav.exists():
            _valid_wav(wav, existing)
        elif existing.get("status") == "accepted":
            _validate_saved_receipt(existing)
        else:
            raise ValueError("LOCAL_WAV_MISSING")
        durable_unlink(path)
        durable_unlink(pcm)
        return 0, 0
    length = state["persisted_bytes"]
    if type(length) is not int or length < 0 or length % 2:
        raise ValueError("LOCAL_CHECKPOINT_INVALID")
    if not length:
        durable_unlink(path)
        durable_unlink(pcm)
        return 0, 0
    with os.fdopen(open_private(pcm, os.O_RDONLY), "rb") as stream:
        audio = stream.read(length)
    if len(audio) != length or hashlib.sha256(audio).hexdigest() != state["checksum_sha256"]:
        raise ValueError("LOCAL_CHECKPOINT_CORRUPTED")
    chunk, overlap = state["chunk_samples"], state["overlap_samples"]
    if (type(chunk) is not int or type(overlap) is not int or not 0 <= overlap < chunk
            or len(audio) > chunk * 2):
        raise ValueError("LOCAL_CHECKPOINT_PROFILE_INVALID")
    if seq and len(audio) <= overlap * 2:
        # Solo solapamiento; no hay audio nuevo para publicar.
        durable_unlink(path)
        durable_unlink(pcm)
        return 0, 0
    from .audio_chunker import save_fragment
    start = seq * (chunk - overlap)
    temporal = dict(session_start_sample=start, session_end_sample=start + len(audio) // 2,
                    new_audio_start_sample=start + (overlap if seq else 0),
                    sample_rate=16000, chunk_samples=chunk, overlap_samples=overlap)
    save_fragment(folder, state["box"], UUID(state["session_id"]), seq, audio,
                  datetime.fromisoformat(state["captured_at"].replace("Z", "+00:00")),
                  temporal=temporal if state["audio_v2"] else None)
    durable_unlink(path)
    durable_unlink(pcm)
    return 1, len(audio) // 2


def _validate_saved_receipt(metadata):
    receipt = metadata.get("receipt", {})
    if (receipt.get("estado") != "aceptado" or receipt.get("formato") != "wav"
            or receipt.get("box") != metadata["box"]
            or receipt.get("session_id") != metadata["session_id"]
            or receipt.get("secuencia") != metadata["sequence"]
            or receipt.get("checksum") != metadata["checksum_sha256"]
            or type(receipt.get("size_bytes")) is not int or receipt["size_bytes"] < 44):
        raise ValueError("LOCAL_RECEIPT_INVALID")


def preserve_on_storage_failure(exc):
    if isinstance(exc, OSError) and exc.errno in {
            errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC), errno.EIO, errno.EROFS, errno.EACCES}:
        raise exc


def _recover_manifest_part(folder, part):
    manifest = part.with_name(part.name[:-5])
    metadata = read_json(part)
    seq = metadata["sequence"]
    validate_identity(metadata, folder, seq)
    if manifest.name != f"{seq:06d}.json" or metadata["filename"] != f"{seq:06d}.wav":
        raise ValueError("LOCAL_MANIFEST_INVALID")
    if manifest.exists():
        old = read_json(manifest)
        if any(old.get(k) != metadata.get(k) for k in
               ("box", "session_id", "sequence", "captured_at", "checksum_sha256", "temporal")):
            raise ValueError("LOCAL_MANIFEST_CONFLICT")
        if old.get("status") == "accepted":
            _validate_saved_receipt(old)
            durable_unlink(part)
            return
    if metadata.get("status") == "accepted":
        _validate_saved_receipt(metadata)
    else:
        _valid_wav(folder / metadata["filename"], metadata)
    durable_replace(part, manifest)


def recover_session(folder):
    """Reconciliar exclusivamente bytes e identidades locales previamente guardados."""
    folder = Path(folder)
    result = {"recovered": 0, "quarantined": 0, "busy": 0, "recovered_samples": 0}
    if folder.is_symlink():
        raise ValueError("LOCAL_SESSION_PATH_INVALID")
    if not folder.exists():
        return result
    try:
        with session_lock(folder):
            # Un .part de estado completo es recuperable sin fechas del filesystem.
            for part in sorted(folder.glob("*.intent.part")) + sorted(folder.glob(".*.checkpoint.part")):
                target = part.with_name(part.name[:-5])
                try:
                    read_json(part)
                    if not target.exists():
                        durable_replace(part, target)
                    elif target.suffix == ".checkpoint":
                        # El estado previo durable es suficiente; no promover bytes sin commit.
                        durable_unlink(part)
                except (ValueError, OSError, TypeError) as exc:
                    preserve_on_storage_failure(exc)
                    quarantine(folder, [part])
                    result["quarantined"] += 1
            for part in sorted(folder.glob("*.json.part")):
                try:
                    _recover_manifest_part(folder, part)
                except (ValueError, KeyError, TypeError, OSError, wave.Error, EOFError) as exc:
                    preserve_on_storage_failure(exc)
                    quarantine(folder, [part], "LOCAL_MANIFEST_INVALID",
                               block=not part.with_name(part.name[:-5]).exists())
                    result["quarantined"] += 1
            for intent in sorted(folder.glob("*.intent")):
                try:
                    result["recovered"] += _recover_intent(folder, intent)
                except (ValueError, KeyError, TypeError, OSError, wave.Error, EOFError, RuntimeError) as exc:
                    preserve_on_storage_failure(exc)
                    quarantine(folder, [intent], "LOCAL_PUBLICATION_INVALID")
                    result["quarantined"] += 1
            for checkpoint in sorted(folder.glob(".*.checkpoint")):
                try:
                    count, samples = _recover_checkpoint(folder, checkpoint)
                    result["recovered"] += count
                    result["recovered_samples"] += samples
                except (ValueError, KeyError, TypeError, OSError, wave.Error, EOFError, RuntimeError) as exc:
                    preserve_on_storage_failure(exc)
                    quarantine(folder, [checkpoint], "LOCAL_CHECKPOINT_INVALID")
                    result["quarantined"] += 1
            for pcm in folder.glob(".*.pcm"):
                stem = pcm.name[1:-4]
                if not (folder / f".{stem}.checkpoint").exists():
                    manifest = folder / f"{stem}.json"
                    try:
                        metadata = read_json(manifest)
                        _valid_wav(folder / metadata["filename"], metadata)
                        durable_unlink(pcm)
                    except (ValueError, KeyError, TypeError, OSError, wave.Error, EOFError) as exc:
                        preserve_on_storage_failure(exc)
                        quarantine(folder, [pcm], "LOCAL_CHECKPOINT_ORPHAN")
                        result["quarantined"] += 1
            # Archivos históricos sin identidad original no se asignan usando mtime.
            for wav in folder.glob("*.wav"):
                if not wav.with_suffix(".json").exists():
                    quarantine(folder, [wav], "LOCAL_MANIFEST_MISSING")
                    result["quarantined"] += 1
            for part in folder.glob("*.wav.part"):
                quarantine(folder, [part], "LOCAL_PUBLICATION_INCOMPLETE")
                result["quarantined"] += 1
    except BlockingIOError:
        result["busy"] = 1
    return result


def recover_local_state(config):
    from .config import state_root
    from .command_journal import CommandJournal
    journal = CommandJournal(state_root(config), config.box_id)
    journal.recover()
    result = {"recovered": 0, "quarantined": 0, "busy": 0, "recovered_samples": 0}
    root = state_root(config) / "fragments"
    if root.exists():
        for folder in root.iterdir():
            if not folder.is_dir() or folder.is_symlink():
                continue
            try:
                if str(UUID(folder.name)) != folder.name:
                    continue
            except ValueError:
                continue
            report = recover_session(folder)
            for key in result:
                result[key] += report[key]
    return result
