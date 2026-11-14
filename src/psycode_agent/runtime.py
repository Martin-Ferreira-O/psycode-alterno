"""Captura, red, agenda y vigilancia progresan separadamente."""
import json
import math
import os
import random
import sys
import threading
import time
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from urllib.parse import urlsplit

from .agent_loop import AgentLoop
from .backend_client import BackendClient
from .config import state_root, restore_configuration
from .control import WebSocketControl, ControlRejected
from .events import ConnectivityJournal
from .filesystem import atomic_write_json, lock_file, open_private, private_directory
from .fragment_store import FragmentStore
from .process_supervision import update_gate
from .protocol import CONFIG_CAPABILITY
from .smile import SmileCollector
from .smile_profile import CAPABILITY as SMILE_CONFIG_CAPABILITY
from .smile_check import CAPABILITY as SMILE_CHECK_CAPABILITY, SmileCheckWorker
from .session_coordinator import StopCaptureError
from .storage_guard import StorageGuard
from .upload_queue import UploadQueue
from .upload_worker import UploadWorker


CONFIG_RETRY_SECONDS = 5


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
    if (not math.isfinite(config.http_timeout) or config.http_timeout <= 0
            or config.control_proxy not in {"direct", "system"}
            or (config.control_ca_file and urlsplit(config.websocket_url).scheme != "wss")):
        raise ValueError("INVALID_CONTROL_POLICY")
    if not config.agent_token:
        raise ValueError("AGENT_CONFIGURATION_INCOMPLETE")
    if min(config.reconnect_max, config.max_clock_skew, config.min_free_bytes) <= 0:
        raise ValueError("INVALID_LIMIT")


def run(config, stop):
    validate_config(config)
    with process_lock(config), ExitStack() as command_gate:
        config = restore_configuration(config)
        if os.getenv("PSYCODE_SUPERVISED") != "1":
            (state_root(config) / "stop.request").unlink(missing_ok=True)
        from .recovery import recover_local_state
        connectivity = ConnectivityJournal(config)
        storage = StorageGuard(config)
        storage_status = storage.check()
        if storage_status["must_stop"]:
            storage.release_for_close()
        collector = None
        control = WebSocketControl(config)
        control.stop_event = stop
        loop = None
        failures = 0
        # Un reinicio con WSS caído no debe inmovilizar HTTPS ya autorizado.
        capability_path = state_root(config) / config.box_id / "last-ready.json"
        audio_v2 = False
        try:
            saved = json.loads(capability_path.read_text(encoding="utf-8"))
            if saved.get("backend_url") == config.backend_url and saved.get("box") == config.box_id:
                audio_v2 = saved.get("audio_v2") is True
        except (OSError, ValueError, AttributeError):
            pass
        effective = replace(config, audio_v2=audio_v2)
        # La reconciliación física es local y precede cualquier espera de WSS.
        loop = AgentLoop(effective, control)
        loop.check_startup_recovery()
        recover_local_state(config)
        try:
            storage.prepare()
        except OSError:
            storage.release_for_close()
        storage_status = storage.check()
        if storage_status["must_stop"]:
            storage.release_for_close()
        control.on_stop = loop.coordinator.request_stop
        stop_request = state_root(config) / "stop.request"
        loop.coordinator.start_allowed = lambda: not stop.is_set() and not stop_request.exists()
        pending_count = 0
        last_phase = None
        configuration_retry_at = 0
        configuration_error = ""

        def report_control(phase, code=""):
            nonlocal last_phase
            if last_phase == (phase, code):
                return
            try:
                atomic_write_json(state_root(config) / "control-status.json", {
                    "phase": phase, "code": code,
                    "observed_at": datetime.now(timezone.utc).isoformat(),
                })
            except OSError:
                return
            last_phase = (phase, code)

        report_control("connecting")
        upload_queue = UploadQueue(FragmentStore(state_root(config) / "fragments"), BackendClient(effective))
        uploader = UploadWorker(upload_queue, connectivity=connectivity)
        uploader.start()

        def install_configuration(updated):
            nonlocal config, effective
            config = effective = replace(updated, audio_v2=effective.audio_v2)
            control.config = config
            upload_queue.client.config = config
            loop.config = loop.coordinator.config = config
            loop.heartbeat_interval = config.heartbeat_interval
        monitor_stop = threading.Event()
        smile_check_stop = None
        gate_held = False
        uses_update_gate = getattr(sys, "frozen", False)

        observations_stop = threading.Event()

        def publish_capture_observations():
            nonlocal pending_count
            target = state_root(config) / config.box_id / "observations" / "current.json"
            next_queue_count = 0
            while not observations_stop.is_set():
                try:
                    atomic_write_json(target, {
                        "version": 1,
                        "box": config.box_id,
                        "observed_at": datetime.now(timezone.utc).isoformat(),
                        "storage_blocked": storage_status["must_stop"],
                        **loop.coordinator.capture_observation(),
                    })
                except (OSError, TypeError, ValueError):
                    pass
                if time.monotonic() >= next_queue_count:
                    try:
                        pending_count = len(FragmentStore(state_root(config) / "fragments").pending())
                    except OSError:
                        pass
                    next_queue_count = time.monotonic() + 5
                observations_stop.wait(2)

        observations = threading.Thread(target=publish_capture_observations,
                                        name="capture-observations", daemon=True)
        observations.start()

        def monitor():
            nonlocal storage_status
            while not monitor_stop.wait(1):
                try:
                    storage_status = storage.check()
                except Exception:
                    storage_status = {"must_stop": True, "free_bytes": 0,
                                      "operational_code": "DISK_LOW"}
                local_stop = (state_root(config) / "stop.request").exists()

                # Sólo escritura local: la sincronización vive en el hilo de red.
                try:
                    code = storage_status.get("operational_code", "")
                    connectivity.record("storage", not bool(code), cause=code)
                except Exception:
                    pass
                if local_stop or storage_status["must_stop"]:
                    try:
                        storage.release_for_close()
                    except OSError:
                        pass
                    runner = loop.coordinator.runner or loop.coordinator._starting_runner
                    if runner is not None:
                        runner.local_end_reason = "DISK_LOW" if storage_status["must_stop"] else "SHUTDOWN"
                        runner.stop()
                    if local_stop:
                        stop.set()
                elif not storage_status.get("reserve_ready", True):
                    try:
                        storage.prepare()
                    except OSError:
                        storage_status = {**storage_status, "must_stop": True,
                                          "operational_code": "DISK_LOW"}

        threading.Thread(target=monitor, name="local-safety", daemon=True).start()
        try:
            while not stop.is_set():
                try:
                    if control._error is not None and isinstance(control._error, (ControlRejected, ConnectionError)):
                        raise control._error
                    if control.connection is None or control._error is not None:
                        if gate_held and not loop.coordinator.capture_in_progress:
                            command_gate.close()
                            gate_held = False
                        control.close()
                        ready = control.open()
                        configuration_retry_at = 0
                        configuration_error = ""
                        control.last_status = -math.inf
                        if SMILE_CONFIG_CAPABILITY in ready["capabilities"] and collector is None:
                            collector = SmileCollector(config)
                            threading.Thread(target=collector.run, name="smile-collector", daemon=True).start()
                        if collector and SMILE_CHECK_CAPABILITY in ready["capabilities"] and smile_check_stop is None:
                            smile_check_stop = threading.Event()
                            worker = SmileCheckWorker(config, smile_check_stop, collector)
                            threading.Thread(target=worker.run, name="smile-check", daemon=True).start()
                        try:
                            connectivity.record("wss", True)
                        except Exception:
                            pass
                        effective = replace(config, audio_v2="audio.v2" in ready["capabilities"],
                            # ready carries the server-wide legacy default;
                            # the negotiated per-PC profile remains authoritative.
                            heartbeat_interval=config.heartbeat_interval if CONFIG_CAPABILITY in ready["capabilities"]
                            else float(ready["heartbeat_interval"]))
                        atomic_write_json(capability_path, {"version": 1, "box": config.box_id,
                            "backend_url": config.backend_url, "audio_v2": effective.audio_v2})
                        control.config = upload_queue.client.config = effective
                        loop.config = effective
                        loop.coordinator.config = effective
                        loop.heartbeat_interval = effective.heartbeat_interval
                        report_control("ready")
                    if stop.is_set() or stop_request.exists():
                        stop.set()
                        break
                    loop.capture_allowed = not storage_status["must_stop"]
                    configure = getattr(type(control), "configure", None)
                    if configure is not None and time.monotonic() >= configuration_retry_at:
                        try:
                            configure(control, effective, install_configuration,
                                capturing=loop.coordinator.capture_in_progress or loop.coordinator.has_control_intervention)
                        except ControlRejected as exc:
                            if not exc.correlated or str(exc) in {"CONNECTION_REPLACED", "CONTROL_CREDENTIAL_INVALID"}:
                                raise
                            configuration_error = str(exc)
                            configuration_retry_at = time.monotonic() + CONFIG_RETRY_SECONDS
                        else:
                            configuration_error = ""
                    loop.configuration_ready = not (
                        configuration_error or getattr(control, "configuration_pending", False) is True
                    )
                    if loop.configuration_ready:
                        report_control("ready")
                    else:
                        report_control("configuration", configuration_error or "CONFIGURATION_PENDING")
                    if uses_update_gate and not gate_held:
                        gate_held = command_gate.enter_context(update_gate(state_root(config)))
                        if not gate_held:
                            command_gate.close()
                            stop.wait(config.control_tick_interval)
                            continue
                    try:
                        loop.tick()
                    finally:
                        if gate_held and not loop.coordinator.capture_in_progress:
                            command_gate.close()
                            gate_held = False
                    if time.monotonic() - getattr(control, "last_status", 0) > 30:
                        control.status(
                            capturing=loop.coordinator.session_id is not None,
                            pending=pending_count,
                            free_bytes=storage_status["free_bytes"],
                            remaining_seconds=storage_status.get("remaining_seconds"),
                            smile_last_sync=collector.last_sync if collector else None,
                            operational_code=(
                                storage_status.get("operational_code", "")
                                or ("RECOVERY_REQUIRED" if loop.coordinator.has_control_intervention else "")
                                or (
                                    "UPLOAD_INTERVENTION"
                                    if uploader
                                    and uploader.failure == "UPLOAD_INTERVENTION"
                                    else (
                                        collector.error
                                        if collector and collector.error
                                        else ""
                                    )
                                )
                            ),
                        )
                        control.last_status = time.monotonic()
                        failures = 0
                    replay = getattr(type(control), "replay_acknowledgements", None)
                    if replay is not None:
                        replay(control, periodic=True)
                    stop.wait(config.control_tick_interval)
                except StopCaptureError:
                    report_control("storage", "AGENT_STOP_FAILED")
                    stop.wait(config.control_tick_interval)
                except ControlRejected as exc:
                    if str(exc) == "CONTROL_CREDENTIAL_INVALID":
                        report_control("access_disabled", str(exc))
                        raise
                    report_control("application", str(exc))
                    if not exc.correlated:
                        control.close()
                        failures += 1
                    if str(exc) == "CONNECTION_REPLACED":
                        stop.wait(random.uniform(120, 180))
                    else:
                        stop.wait(random.uniform(1, min(60, max(2, config.reconnect_max))))
                except (ConnectionError, TimeoutError, OSError) as exc:
                    failures += 1
                    if not isinstance(exc, (ConnectionError, TimeoutError)) and control.connection is not None:
                        report_control("storage", "LOCAL_STORAGE_ERROR")
                    else:
                        phase = getattr(control, "phase", "connecting")
                        if not isinstance(phase, str):
                            phase = "connecting"
                        code = str(exc)
                        if not code.isascii() or not code.isidentifier() or not code.isupper():
                            code = "TLS_ERROR" if type(exc).__name__.startswith("SSL") else "CONNECTION_ERROR"
                        report_control(phase if phase != "ready" else "disconnected", code)
                        control.close()
                        try:
                            connectivity.record("wss", False, cause="TIMEOUT" if isinstance(exc, TimeoutError)
                                                else "CONNECTION_ERROR")
                        except Exception:
                            pass
                    ceiling = min(60.0, config.reconnect_max, 2 ** min(failures, 16))
                    delay = random.uniform(ceiling / 2, ceiling)
                    retry_after = getattr(exc, "retry_after", 0)
                    if retry_after:
                        delay = max(retry_after, delay) + random.uniform(0, min(10, delay))
                    stop.wait(delay)
        finally:
            control.close()
            monitor_stop.set()
            observations_stop.set()
            observations.join(timeout=1)
            if not observations.is_alive():
                try:
                    (state_root(config) / config.box_id / "observations" / "current.json").unlink(missing_ok=True)
                except OSError:
                    pass
            if smile_check_stop is not None:
                smile_check_stop.set()
            if collector:
                collector.stop.set()
            storage.release_for_close()
            if loop is not None:
                loop.coordinator.shutdown_after_control_failure()
            if uploader is not None:
                uploader.stop(timeout=2)
