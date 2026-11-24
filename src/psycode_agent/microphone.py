"""Descubrimiento de entradas y proceso aislado que posee el micrófono."""
import ctypes
import json
import math
import os
import queue
import struct
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .command_journal import CommandJournal
from .filesystem import lock_file, open_private

SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH = 2
BLOCK_FRAMES = 800
PCM_HEADER = struct.Struct("<dI")
CLOSE_TIMEOUT = 2.0
DISCONTINUITY_EXIT_CODE = 2
INPUT_OVERFLOW_EXIT_CODE = 3
INPUT_UNDERFLOW_EXIT_CODE = 4
PCM_QUEUE_FULL_EXIT_CODE = 5


def _wasapi_endpoint_id(audio, index):
    try:
        # Usar la misma DLL que inicializó sounddevice para resolver su índice.
        get_device = ctypes.CDLL(audio._libname).PaWasapi_GetIMMDevice
    except (AttributeError, OSError):
        return ""
    get_device.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)]
    get_device.restype = ctypes.c_int
    device = ctypes.c_void_p()
    if get_device(index, ctypes.byref(device)) != 0 or not device:
        return ""

    # PortAudio conserva la propiedad de IMMDevice. GetId es el método 5
    # de su tabla COM y devuelve una cadena que el llamador debe liberar.
    methods = ctypes.cast(device, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    get_id = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(methods[5])
    value = ctypes.c_void_p()
    free = ctypes.windll.ole32.CoTaskMemFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = None
    try:
        if get_id(device, ctypes.byref(value)) == 0 and value:
            return ctypes.wstring_at(value)
        return ""
    finally:
        if value:
            free(value)


def _devices(audio, *, include_endpoint_ids=False):
    apis = audio.query_hostapis()
    for device in audio.query_devices():
        api = apis[device["hostapi"]]
        index = device["index"]
        if device["max_input_channels"] < 1:
            continue
        if sys.platform == "win32":
            # Las versiones de PortAudio que enumeran loopback identifican esas
            # salidas con este sufijo. La DLL 19.7 incluida enumera solo entradas reales.
            if api["name"] != "Windows WASAPI" or device["name"].endswith(" [Loopback]"):
                continue
        item = {"index": index, "name": device["name"], "api": api["name"],
                "default": index == api["default_input_device"] if sys.platform == "win32"
                else index == audio.default.device[0]}
        if sys.platform == "win32" and include_endpoint_ids:
            item["endpoint_id"] = _wasapi_endpoint_id(audio, index)
        yield item


def _select_input(devices, name, endpoint_id=""):
    if endpoint_id:
        matches = [device for device in devices if device.get("endpoint_id") == endpoint_id]
    elif name:
        matches = [device for device in devices if device["name"] == name]
    else:
        matches = [device for device in devices if device["default"]]
    if len(matches) != 1:
        code = "MICROPHONE_AMBIGUOUS" if matches else "MICROPHONE_NOT_FOUND"
        raise RuntimeError(code)
    return matches[0]


def _input_settings(audio, device):
    settings = dict(device=device["index"], samplerate=SAMPLE_RATE,
                    channels=CHANNELS, dtype="int16")
    if device["api"] == "Windows WASAPI":
        settings["extra_settings"] = audio.WasapiSettings(auto_convert=True)
    return settings


def _inventory(name, endpoint_id):
    import sounddevice as audio

    devices = list(_devices(audio, include_endpoint_ids=True))
    try:
        selected = _select_input(devices, name, endpoint_id)
    except RuntimeError as exc:
        return {"devices": devices, "state": str(exc)}
    try:
        audio.check_input_settings(**_input_settings(audio, selected))
    except audio.PortAudioError:
        return {"devices": devices, "state": "MICROPHONE_FORMAT_UNAVAILABLE"}
    return {"devices": devices, "state": "ready", "selected": selected["name"]}


def _worker_command():
    return [sys.executable, "-m", "psycode_agent.microphone"]


def _process_options():
    return dict(stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)


def microphone_status(name="", *, endpoint_id=""):
    """Enumerar dispositivos en un proceso nuevo sin abrir un stream de captura."""
    try:
        request = {"name": name, "endpoint_id": endpoint_id}
        result = subprocess.run([*_worker_command(), "--devices"], input=json.dumps(request).encode() + b"\n",
                                stdout=subprocess.PIPE, timeout=5, check=True, **_process_options())
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return {"devices": [], "state": "MICROPHONE_UNAVAILABLE"}


@contextmanager
def _microphone_lock(root):
    with os.fdopen(open_private(Path(root) / "microphone.lock", os.O_CREAT | os.O_RDWR), "r+b") as stream:
        lock_file(stream, blocking=False)
        yield


def wait_until_idle(root):
    """Esperar la liberación del dispositivo si acaba de morir el proceso padre."""
    limit = time.monotonic() + CLOSE_TIMEOUT + 1
    while True:
        try:
            with _microphone_lock(root):
                return
        except OSError as exc:
            if time.monotonic() >= limit:
                raise RuntimeError("MICROPHONE_CLOSE_UNCONFIRMED") from exc
            time.sleep(0.05)


def open_worker(config, root, command_id, session_id, deadline, *, clock=None):
    payload = json.dumps({
        "root": str(root), "box": config.box_id, "command_id": str(command_id),
        "session_id": str(session_id), "name": getattr(config, "audio_input", ""),
        "endpoint_id": getattr(config, "audio_input_id", ""),
        "deadline": deadline,
        "clock": [clock[0], clock[1].isoformat(), clock[2].isoformat()] if clock else None,
    }).encode() + b"\n"
    child = subprocess.Popen(_worker_command(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, **_process_options())
    try:
        child.stdin.write(payload)
        child.stdin.flush()
    except BaseException:
        close_worker(child)
        child.stdout.close()
        raise
    return child


def close_worker(child):
    """Cerrar el canal de vida y cortar incluso si el controlador de audio no responde."""
    try:
        child.stdin.close()
    except OSError:
        pass
    try:
        return child.wait(timeout=CLOSE_TIMEOUT + 0.5)
    except subprocess.TimeoutExpired:
        child.kill()
        return child.wait(timeout=CLOSE_TIMEOUT)


def _authorization(request):
    saved = CommandJournal(request["root"], request["box"]).get(request["command_id"])
    if (saved is None or saved["state"] != "prepared" or saved["kind"] != "inicio"
            or saved["session_id"] != request["session_id"]):
        raise RuntimeError("MICROPHONE_AUTHORIZATION_INVALID")
    start = datetime.fromisoformat(saved["scheduled_start"])
    end = datetime.fromisoformat(saved["scheduled_end"])
    tick = time.monotonic()
    clock = request.get("clock")
    if clock is not None:
        origin, lower, upper = clock
        if not math.isfinite(origin) or origin > tick:
            raise RuntimeError("MICROPHONE_AUTHORIZATION_INVALID")
        elapsed = timedelta(seconds=tick - origin)
        earliest = datetime.fromisoformat(lower) + elapsed
        latest = datetime.fromisoformat(upper) + elapsed
    else:
        earliest = latest = datetime.now(timezone.utc)
    deadline = request["deadline"]
    if not (start <= earliest <= latest < end and math.isfinite(deadline) and deadline > tick):
        raise RuntimeError("MICROPHONE_AUTHORIZATION_EXPIRED")
    return min(deadline, tick + (end - latest).total_seconds())


def _stream_pcm(request, source, output):
    deadline = _authorization(request)
    stop = threading.Event()
    finished = threading.Event()
    fault = threading.Event()
    fault_code = 0
    blocks = queue.Queue(maxsize=40)

    def stop_and_enforce():
        stop.set()
        if not finished.wait(CLOSE_TIMEOUT):
            os._exit(1)

    def watch_parent():
        try:
            # No dejar un lector con el bloqueo del buffer de Python durante la salida.
            os.read(source.fileno(), 1)
        finally:
            stop_and_enforce()

    def watch_deadline():
        if not finished.wait(max(0, deadline - time.monotonic())):
            stop_and_enforce()

    threading.Thread(target=watch_parent, daemon=True).start()
    threading.Thread(target=watch_deadline, daemon=True).start()
    try:
        with _microphone_lock(request["root"]):
            import sounddevice as audio

            endpoint_id = request["endpoint_id"]
            devices = list(_devices(audio, include_endpoint_ids=bool(endpoint_id)))
            device = _select_input(devices, request["name"], endpoint_id)
            settings = _input_settings(audio, device)
            if stop.is_set() or time.monotonic() >= deadline:
                return 0

            def receive(data, frames, times, status):
                nonlocal fault_code
                now = time.monotonic()
                if stop.is_set() or now >= deadline:
                    raise audio.CallbackAbort
                if status.input_overflow or status.input_underflow:
                    fault_code = INPUT_OVERFLOW_EXIT_CODE if status.input_overflow else INPUT_UNDERFLOW_EXIT_CODE
                    fault.set()
                    raise audio.CallbackAbort
                # El reloj ADC comparte origen con currentTime, no con el reloj de pared.
                age = times.currentTime - times.inputBufferAdcTime
                if not 0 < age <= 2:
                    age = frames / SAMPLE_RATE
                first = now - age
                skip = min(frames, max(0, math.ceil((opened_at - first) * SAMPLE_RATE)))
                end = min(frames, max(0, math.floor((deadline - first) * SAMPLE_RATE)))
                if end <= skip:
                    return
                try:
                    blocks.put_nowait((first + skip / SAMPLE_RATE,
                                       bytes(data[skip * SAMPLE_WIDTH:end * SAMPLE_WIDTH])))
                except queue.Full:
                    fault_code = PCM_QUEUE_FULL_EXIT_CODE
                    fault.set()
                    raise audio.CallbackAbort

            stream = audio.RawInputStream(blocksize=BLOCK_FRAMES, callback=receive, **settings)
            opened_at = time.monotonic()
            try:
                if stop.is_set() or opened_at >= deadline:
                    return 0
                stream.start()
                while not stop.is_set() and not fault.is_set() and stream.active:
                    try:
                        timestamp, pcm = blocks.get(timeout=0.1)
                    except queue.Empty:
                        continue
                    output.write(PCM_HEADER.pack(timestamp, len(pcm)) + pcm)
                    output.flush()
            finally:
                stream.close()
            while not blocks.empty():
                timestamp, pcm = blocks.get_nowait()
                output.write(PCM_HEADER.pack(timestamp, len(pcm)) + pcm)
                output.flush()
            if fault.is_set():
                return fault_code
            return 0 if stop.is_set() or time.monotonic() >= deadline else 1
    finally:
        finished.set()


def _stdio(index, mode):
    stream = sys.stdin if index == 0 else sys.stdout
    if stream is not None:
        return stream.buffer
    # El ejecutable windowed no crea sys.std*, incluso con pipes heredados.
    import ctypes
    import msvcrt
    from ctypes import wintypes

    get_handle = ctypes.windll.kernel32.GetStdHandle
    get_handle.argtypes = [wintypes.DWORD]
    get_handle.restype = wintypes.HANDLE
    handle = get_handle(-10 if index == 0 else -11)
    if not handle or handle == wintypes.HANDLE(-1).value:
        raise OSError("MICROPHONE_PIPE_UNAVAILABLE")
    fd = msvcrt.open_osfhandle(handle, os.O_BINARY | (os.O_RDONLY if index == 0 else os.O_WRONLY))
    return os.fdopen(fd, mode)


def main():
    try:
        source = _stdio(0, "rb")
        output = _stdio(1, "wb")
        request = json.loads(source.readline(16384))
        if sys.argv[1:] == ["--devices"]:
            output.write(json.dumps(_inventory(**request)).encode())
            output.flush()
            return 0
        return _stream_pcm(request, source, output)
    except Exception:
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
