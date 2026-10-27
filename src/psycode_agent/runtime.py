"""Entrada autónoma. Captura, red, agenda y vigilancia progresan separadamente."""
import json
import os
import random
import shutil
import threading
import time
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit
from .agent_loop import AgentLoop
from .config import state_root
from .control import WebSocketControl, ControlRejected
from .filesystem import lock_file, open_private, private_directory
from .smile import SmileCollector
from .fragment_store import FragmentStore
from .backend_client import BackendClient
from .upload_queue import UploadQueue
from .upload_worker import UploadWorker

@contextmanager
def process_lock(config):
    root = state_root(config)
    private_directory(root)
    fd = open_private(root / "agent.lock", os.O_CREAT | os.O_RDWR)
    with os.fdopen(fd, "r+b") as stream:
        try:
            lock_file(stream, blocking=False)
        except OSError:
            raise RuntimeError("AGENT_ALREADY_RUNNING") from None
        yield


def validate_config(config):
    for value, secure, local in ((config.backend_url, "https", "http"), (config.websocket_url, "wss", "ws")):
        url = urlsplit(value)
        if (not url.hostname or url.username or url.password or url.query or url.fragment
                or not (url.scheme == secure or (url.scheme == local and url.hostname in {"localhost", "127.0.0.1", "::1"}))):
            raise ValueError("SECURE_URL_REQUIRED")
    if not config.agent_token or not config.stream_url:
        raise ValueError("AGENT_CONFIGURATION_INCOMPLETE")
    if min(config.reconnect_max, config.max_clock_skew, config.min_free_bytes,
           config.smile_interval, config.smile_timeout, config.recording_retention_days) <= 0:
        raise ValueError("INVALID_LIMIT")


def run(config, stop):
    validate_config(config)
    with process_lock(config):
        (state_root(config) / "stop.request").unlink(missing_ok=True)
        collector = SmileCollector(config) if config.smile_source else None
        if collector:
            threading.Thread(target=collector.run, name="smile-collector", daemon=True).start()
        control = WebSocketControl(config)
        loop = None
        failures = 0
        uploader = None
        heartbeat_stop = threading.Event()
        monitor_stop = threading.Event()
        def monitor():
            while not monitor_stop.wait(0.25):
                local_stop = (state_root(config) / "stop.request").exists()
                low_disk = shutil.disk_usage(state_root(config)).free < config.min_free_bytes
                if local_stop or low_disk:
                    stop.set()
                    if loop is not None and loop.coordinator.runner is not None:
                        loop.coordinator.runner.stop()
        threading.Thread(target=monitor, name="local-safety", daemon=True).start()
        try:
            while not stop.is_set():
                try:
                    if control.connection is None or control._error is not None:
                        control.close()
                        ready = control.open()
                        if loop is not None and loop.config.audio_v2 != ("audio.v2" in ready["capabilities"]):
                            raise ControlRejected("CAPABILITIES_CHANGED")
                        if loop is None:
                            effective = replace(config, audio_v2="audio.v2" in ready["capabilities"], heartbeat_interval=float(ready["heartbeat_interval"]))
                            loop = AgentLoop(effective, control)
                            try:
                                loop.check_startup_recovery()
                            except RuntimeError:
                                control.status(operational_code="RECOVERY_REQUIRED")
                                raise
                            from .recordings import inventory
                            inventory(config, cleanup=True)
                            def upload_failure():
                                coord = loop.coordinator
                                if coord.runner is not None:
                                    coord.runner.stop()
                            uploader = UploadWorker(UploadQueue(FragmentStore(state_root(config) / "fragments"),
                                BackendClient(effective)), on_failure=upload_failure)
                            uploader.start()
                            def heartbeats():
                                while not heartbeat_stop.wait(config.heartbeat_interval):
                                    try:
                                        if loop.coordinator.session_id is not None:
                                            loop.coordinator.heartbeat()
                                    except Exception:
                                        pass
                            threading.Thread(target=heartbeats, name="session-heartbeat", daemon=True).start()
                            def immediate_stop(command):
                                coord = loop.coordinator
                                if coord.session_id == command.session_id and coord.runner is not None:
                                    coord.runner.authorized_end = min(coord.runner.authorized_end or command.scheduled_end, command.scheduled_end)
                                    coord.runner.stop()
                                elif coord._starting_session == command.session_id and coord._starting_runner is not None:
                                    coord._starting_runner.authorized_end = min(coord._starting_runner.authorized_end or command.scheduled_end, command.scheduled_end)
                                    coord._starting_runner.stop()
                            control.on_stop = immediate_stop
                    loop.tick()
                    failures = 0
                    pending = len(FragmentStore(state_root(config) / "fragments").pending())
                    free = shutil.disk_usage(state_root(config)).free
                    if free < config.min_free_bytes:
                        loop.coordinator.shutdown_after_control_failure()
                        raise ControlRejected("DISK_LOW")
                    if time.monotonic() - getattr(control, "last_status", 0) > 30:
                        control.status(obs="ready", capturing=loop.coordinator.session_id is not None,
                            pending=pending, free_bytes=free,
                            smile_last_sync=collector.last_sync if collector else None,
                            operational_code="UPLOAD_INTERVENTION" if uploader and uploader.failure else (
                                collector.error if collector and collector.error else ""))
                        control.last_status = time.monotonic()
                    stop.wait(config.control_tick_interval)
                except (ConnectionError, TimeoutError, OSError):
                    failures += 1
                    if failures >= config.control_max_failures:
                        if loop is not None:
                            loop.coordinator.shutdown_after_control_failure()
                        raise RuntimeError("CONTROL_RETRIES_EXHAUSTED") from None
                    stop.wait(random.uniform(0.5, 1.5) * min(config.reconnect_max, 2 ** failures))
                except ControlRejected:
                    raise
        finally:
            monitor_stop.set()
            heartbeat_stop.set()
            if collector:
                collector.stop.set()
            if uploader is not None:
                uploader.stop(timeout=2)
            if loop is not None:
                loop.coordinator.shutdown_after_control_failure()
            control.close()
