"""Preferencia de destino y copia WAV de las muestras publicadas de una sesión."""

import json
import os
from pathlib import Path
from queue import SimpleQueue
import shutil
import struct
from tempfile import NamedTemporaryFile, TemporaryFile
from threading import Event, Thread
import wave

from .filesystem import atomic_write_json, durable_unlink, private_directory, publish_file
from .microphone import CHANNELS, SAMPLE_RATE, SAMPLE_WIDTH
from .settings_file import read_private_text


_PREFERENCE = "local-recording-folder.json"
_RESULT = "local-recording-result.json"


def local_recording_folder(root):
    value = json.loads(read_private_text(root / _PREFERENCE) or "null")
    if value is None:
        return None
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ValueError("La carpeta de grabaciones debe ser una ruta absoluta.")
    return Path(value)


def select_recording_folder(root, directory):
    folder = None
    if directory is not None:
        directory = Path(directory)
        if not directory.is_absolute() or not directory.is_dir():
            raise ValueError("Selecciona una carpeta existente.")
        directory = directory.resolve(strict=True)
        if directory.is_relative_to((root / "fragments").resolve()):
            raise ValueError("Elige una carpeta fuera del directorio de fragmentos pendientes.")
        folder = directory / "Psycode Audio"
        private_directory(folder)
        with TemporaryFile(dir=folder):
            pass
    atomic_write_json(root / _PREFERENCE, str(folder) if folder is not None else None)


def local_recording_result(root):
    return json.loads(read_private_text(root / _RESULT) or "null")


def _report(root, result):
    try:
        atomic_write_json(root / _RESULT, result)
    except OSError:
        pass


def session_recording(root, session_id, min_free_bytes):
    try:
        folder = local_recording_folder(root)
    except (OSError, ValueError):
        _report(root, "unavailable")
        return None
    return _SessionRecording(root, folder, session_id, min_free_bytes) if folder else None


class _SessionRecording:
    def __init__(self, root, folder, session_id, min_free_bytes):
        self.root = root
        self.folder = folder
        self.session_id = session_id
        self.min_free_bytes = min_free_bytes
        self.pending = SimpleQueue()
        self.failed = Event()
        self.thread = None

    def append(self, audio, skip, captured_at):
        if self.failed.is_set():
            return
        # Un destino lento puede perder la copia local, sin bloquear la
        # publicación de los fragmentos que usa el análisis.
        if self.pending.qsize() >= 4:
            self.failed.set()
            return
        if self.thread is None:
            stamp = captured_at.astimezone().strftime("%Y-%m-%d_%H-%M-%S")
            destination = self.folder / f"{stamp}_{self.session_id}.wav"
            thread = Thread(target=self._write, args=(destination,), name="local-session-wav", daemon=True)
            try:
                thread.start()
            except RuntimeError:
                self.failed.set()
                _report(self.root, "unavailable")
                return
            self.thread = thread
        self.pending.put((audio, skip))

    def finish(self):
        if self.thread is not None:
            self.pending.put(None)
            self.thread.join(timeout=1)

    def _write(self, destination):
        temporary = None
        result = "write_failed"
        try:
            folder = destination.parent
            if not folder.is_dir():
                raise OSError("LOCAL_RECORDING_FOLDER_UNAVAILABLE")
            private_directory(folder)
            with NamedTemporaryFile(dir=folder, prefix="audio-", suffix=".wav.part", delete=False) as stream:
                temporary = Path(stream.name)
                with wave.open(stream, "wb") as wav:
                    wav.setnchannels(CHANNELS)
                    wav.setsampwidth(SAMPLE_WIDTH)
                    wav.setframerate(SAMPLE_RATE)
                    while (item := self.pending.get()) is not None:
                        if self.failed.is_set():
                            return
                        audio, skip = item
                        samples = memoryview(audio)[skip:]
                        if shutil.disk_usage(folder).free <= self.min_free_bytes + len(samples) + 44:
                            result = "disk_low"
                            return
                        wav.writeframesraw(samples)
                stream.flush()
                os.fsync(stream.fileno())
            if not self.failed.is_set():
                publish_file(temporary, destination)
                result = "saved"
        except (OSError, ValueError, wave.Error, struct.error):
            pass
        finally:
            if result != "saved":
                self.failed.set()
            if temporary is not None:
                try:
                    durable_unlink(temporary)
                except OSError:
                    pass
            _report(self.root, result)
