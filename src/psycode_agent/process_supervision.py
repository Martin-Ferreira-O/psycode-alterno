"""Arranque permanente y parada coordinada; no ejecuta captura desde la interfaz."""
from contextlib import contextmanager
from datetime import datetime, timezone
import errno
import hashlib
import os
import random
from pathlib import Path
import subprocess
import sys
import threading
import time

from .settings_file import protected_config, read_settings
from .filesystem import atomic_write_json, lock_file, open_private, private_directory


def runtime_root(env_file):
    values = read_settings(env_file) if Path(env_file).exists() else {}
    configured = values.get('AGENT_STATE_ROOT')
    if configured:
        result = Path(configured)
        if not result.is_absolute():
            raise ValueError('AGENT_STATE_ROOT debe ser una ruta absoluta.')
        return result
    directory = Path(env_file).absolute().parent
    return (directory.parent if protected_config(env_file) else directory) / 'state'


def application_command(action, env_file):
    program = [sys.executable] if getattr(sys, 'frozen', False) else [sys.executable, '-m', 'psycode_agent']
    return [*program, action, '--env-file', str(Path(env_file).absolute())]


def process_options():
    return dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)


def record_background_failure(env_file, action, error):
    """Conservar el origen técnico del código 1 sin guardar mensajes de excepción."""
    sample = {
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "error_type": type(error).__name__,
    }
    frame = error.__traceback__
    while frame is not None:
        module = frame.tb_frame.f_globals.get("__name__", "")
        if module.startswith("psycode_agent."):
            sample["location"] = f"{module}.{frame.tb_frame.f_code.co_name}:{frame.tb_lineno}"
        frame = frame.tb_next
    for field in ("winerror", "errno"):
        code = getattr(error, field, None)
        if type(code) is int:
            sample[field] = code
    atomic_write_json(env_file.with_name(f"{action}-failure.json"), sample)


@contextmanager
def supervisor_lock(root):
    private_directory(root)
    with os.fdopen(open_private(root / 'supervisor.lock', os.O_CREAT | os.O_RDWR), 'r+b') as stream:
        lock_file(stream, blocking=False)
        yield


@contextmanager
def update_gate(root):
    """Excluir nuevas órdenes mientras el instalador solicita la parada."""
    with os.fdopen(open_private(root / 'update.lock', os.O_CREAT | os.O_RDWR), 'r+b') as stream:
        try:
            lock_file(stream, blocking=False)
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            yield False
        else:
            yield True


def _status(root, state):
    try:
        atomic_write_json(root / 'supervisor-status.json', {
            'version': 1, 'state': state, 'observed_at': datetime.now(timezone.utc).isoformat(),
        })
    except OSError:
        # El diagnóstico es secundario: disco lleno no debe dejar huérfano al
        # agente ni impedir su cierre coordinado o la recuperación del proceso.
        pass


def request_stop(env_file, *, wait_seconds=0):
    root = runtime_root(env_file)
    private_directory(root)
    deadline = time.monotonic() + wait_seconds
    while True:
        os.close(open_private(root / 'stop.request', os.O_CREAT | os.O_WRONLY))
        try:
            # Ambos locks deben estar libres; nunca matar el proceso para actualizar.
            with supervisor_lock(root):
                with os.fdopen(open_private(root / 'agent.lock', os.O_CREAT | os.O_RDWR), 'r+b') as stream:
                    lock_file(stream, blocking=False)
                    return True
        except OSError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.1)


def _wait_for_child(child, root):
    # Dar tiempo al cierre del micrófono y su journal. Si el hijo no progresa,
    # el cierre del pipe de vida también detiene el subproceso de audio.
    try:
        child.wait(timeout=70)
    except subprocess.TimeoutExpired:
        _status(root, "stop_timeout")
        child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)


def supervise(env_file, stop=None):
    env_file = Path(env_file).absolute()
    root = runtime_root(env_file)
    stop = stop or threading.Event()
    with supervisor_lock(root):
        (root / 'stop.request').unlink(missing_ok=True)
        failures = 0
        while not stop.is_set() and not (root / 'stop.request').exists():
            child_env = dict(os.environ)
            values = read_settings(env_file)
            for key in values:
                child_env.pop(key, None)
            child_env['PSYCODE_SUPERVISED'] = '1'
            started = time.monotonic()
            fingerprint = hashlib.sha256(env_file.read_bytes()).digest()
            (root / "control-status.json").unlink(missing_ok=True)
            _status(root, 'starting')
            child = subprocess.Popen(application_command('run', env_file), env=child_env, **process_options())
            try:
                while child.poll() is None:
                    _status(root, 'running')
                    if stop.wait(1) or (root / 'stop.request').exists():
                        os.close(open_private(root / 'stop.request', os.O_CREAT | os.O_WRONLY))
                        # El agente cierra el micrófono y persiste el WAV final.
                        _wait_for_child(child, root)
                        break
            finally:
                if child.poll() is None:
                    os.close(open_private(root / 'stop.request', os.O_CREAT | os.O_WRONLY))
                    _wait_for_child(child, root)
            if stop.is_set() or (root / 'stop.request').exists():
                break
            failures = 0 if time.monotonic() - started >= 120 else failures + 1
            pending_installation = env_file.with_name('.' + env_file.name + '.installation.json').exists()
            if child.returncode == 78 and not pending_installation:
                _status(root, 'access_disabled')
                # Una clave rechazada no produce intentos de autenticación sin fin.
                while not stop.wait(1) and not (root / 'stop.request').exists():
                    if hashlib.sha256(env_file.read_bytes()).digest() != fingerprint:
                        break
            else:
                _status(root, 'recovering')
                ceiling = min(60, 2 ** min(failures, 6))
                deadline = time.monotonic() + random.uniform(ceiling / 2, ceiling)
                while not stop.wait(1) and time.monotonic() < deadline and not (root / 'stop.request').exists():
                    pass
        _status(root, 'stopped')
