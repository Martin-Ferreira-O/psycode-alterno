"""Configuración dotenv privada y variante Windows protegida por DPAPI."""

import os
from io import StringIO
from pathlib import Path

from dotenv import dotenv_values

from .filesystem import durable_replace, open_private


def protected_config(path):
    return Path(path).suffix.lower() == ".dpapi"


def _dpapi(data, *, encrypt):
    if os.name != "nt":
        raise OSError("DPAPI requiere Windows.")
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]

    library = ctypes.WinDLL("crypt32", use_last_error=True)
    crypt = library.CryptProtectData if encrypt else library.CryptUnprotectData
    crypt.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                      ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    crypt.restype = wintypes.BOOL
    free = ctypes.WinDLL("kernel32").LocalFree
    free.argtypes = [ctypes.c_void_p]
    free.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(data)
    source, result = Blob(len(data), ctypes.addressof(buffer)), Blob()
    # CRYPTPROTECT_UI_FORBIDDEN y alcance del usuario actual.
    try:
        if not crypt(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.string_at(result.data, result.size)
        finally:
            ctypes.memset(result.data, 0, result.size)
            free(result.data)
    finally:
        ctypes.memset(buffer, 0, len(data))


def read_private_text(path, *, protected=False):
    try:
        with os.fdopen(open_private(path, os.O_RDONLY), "rb") as stream:
            data = stream.read()
    except FileNotFoundError:
        return ""
    if protected:
        data = _dpapi(data, encrypt=False)
    return data.decode("utf-8")


def read_settings(path):
    if not protected_config(path):
        return dotenv_values(path, interpolate=False)
    return dotenv_values(stream=StringIO(read_private_text(path, protected=True)), interpolate=False)


def with_settings(original, values):
    # Las últimas definiciones prevalecen. Sustituir al guardar para no
    # acumular versiones antiguas de las credenciales dentro del cifrado.
    current = dotenv_values(stream=StringIO(original), interpolate=False)
    current.update(values)
    lines = []
    for key, value in current.items():
        if value is None:
            lines.append(key)
        else:
            escaped = str(value).replace("\\", "\\\\").replace("'", "\\'")
            lines.append(f"{key}='{escaped}'")
    return "\n".join(lines) + "\n"


def write_private_text(path, text, *, protected=False):
    data = text.encode("utf-8")
    if protected:
        data = _dpapi(data, encrypt=True)
    temporary = path.with_name(path.name + ".part")
    with os.fdopen(open_private(temporary, os.O_CREAT | os.O_TRUNC | os.O_WRONLY), "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    durable_replace(temporary, path)
