"""Relay SRT/RTSP privado de la instalación Windows."""

import ctypes
from ctypes import Structure, byref, c_size_t, c_uint64, sizeof
from ctypes import wintypes
import os
from pathlib import Path
import re
import socket
import subprocess
import sys


RTSP_LOCAL = ("127.0.0.1", 8554)


def uses_local_relay(stream_url):
    return re.fullmatch(r"rtsp://127\.0\.0\.1:8554/sala[1-9][0-9]{0,11}", stream_url or "") is not None


def mediamtx_command():
    if not getattr(sys, "frozen", False):
        return None
    directory = Path(sys.executable).parent / "MediaMTX"
    executable, config = directory / "mediamtx.exe", directory / "mediamtx-local.yml"
    if executable.is_file() and config.is_file():
        return [str(executable), str(config)]
    return None


def _local_port_in_use():
    try:
        with socket.create_connection(RTSP_LOCAL, timeout=0.2):
            return True
    except OSError:
        return False


class LocalMediaRelay:
    def __init__(self):
        self._job = None
        self._process = None

    def ensure_running(self, values):
        if os.name != "nt" or not uses_local_relay(values.get("STREAM_URL")):
            return
        if self._process is not None and self._process.poll() is None:
            return
        try:
            command = mediamtx_command()
            if not command or _local_port_in_use():
                return
            if self._job is None:
                self._job = _ProcessJob()
            # MediaMTX acepta sobreescrituras por entorno. Mantener los listeners
            # y la configuración del instalador aunque existan ajustes antiguos.
            env = {key: value for key, value in os.environ.items()
                   if not key.upper().startswith(("MTX_", "RTSP_")) and key not in values}
            process = subprocess.Popen(command, cwd=Path(command[0]).parent, env=env,
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
            try:
                self._job.assign(process.pid)
            except OSError:
                process.terminate()
                process.wait(timeout=3)
                raise
            self._process = process
        except (OSError, subprocess.TimeoutExpired):
            # Mantener el control central disponible. Soporte detecta si el relay
            # no abrió el puerto y el supervisor vuelve a intentar.
            pass

    def close(self):
        if self._job is not None:
            self._job.close()
        if self._process is not None:
            self._process.wait(timeout=3)


class _BasicJobLimits(Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", c_uint64), ("PerJobUserTimeLimit", c_uint64),
        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", c_size_t),
        ("MaximumWorkingSetSize", c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD),
    ]


class _ExtendedJobLimits(Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicJobLimits), ("IoInfo", c_uint64 * 6),
        ("ProcessMemoryLimit", c_size_t), ("JobMemoryLimit", c_size_t),
        ("PeakProcessMemoryUsed", c_size_t), ("PeakJobMemoryUsed", c_size_t),
    ]


class _ProcessJob:
    """Windows detiene el relay incluso si el supervisor termina por la fuerza."""

    def __init__(self):
        kernel = self._kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        handle, boolean, dword = wintypes.HANDLE, wintypes.BOOL, wintypes.DWORD
        kernel.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        kernel.CreateJobObjectW.restype = handle
        kernel.SetInformationJobObject.argtypes = [handle, dword, wintypes.LPVOID, dword]
        kernel.SetInformationJobObject.restype = boolean
        kernel.OpenProcess.argtypes = [dword, boolean, dword]
        kernel.OpenProcess.restype = handle
        kernel.AssignProcessToJobObject.argtypes = [handle, handle]
        kernel.AssignProcessToJobObject.restype = boolean
        kernel.CloseHandle.argtypes = [handle]
        kernel.CloseHandle.restype = boolean

        self._handle = kernel.CreateJobObjectW(None, None)
        if not self._handle:
            raise ctypes.WinError()
        limits = _ExtendedJobLimits()
        limits.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        # JobObjectExtendedLimitInformation = 9.
        if not kernel.SetInformationJobObject(self._handle, 9, byref(limits), sizeof(limits)):
            error = ctypes.WinError()
            self.close()
            raise error

    def assign(self, pid):
        process = self._kernel.OpenProcess(0x0101, False, pid)  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
        if not process:
            raise ctypes.WinError()
        try:
            if not self._kernel.AssignProcessToJobObject(self._handle, process):
                raise ctypes.WinError()
        finally:
            self._kernel.CloseHandle(process)

    def close(self):
        if self._handle:
            self._kernel.CloseHandle(self._handle)
            self._handle = None
