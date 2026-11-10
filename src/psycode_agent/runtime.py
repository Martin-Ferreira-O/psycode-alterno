"""Captura, red, agenda y vigilancia progresan separadamente."""
import json
import os
import random
import shutil
import sys
import threading
import time
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from .obs_controller import OBSController
from urllib.parse import urlsplit

from .agent_loop import AgentLoop
from .backend_client import BackendClient
from .config import state_root
from .control import WebSocketControl, ControlRejected
from .events import ConnectivityJournal
from .filesystem import atomic_write_json, lock_file, open_private, private_directory
from .fragment_store import FragmentStore
from .process_supervision import update_gate
from .smile import SmileCollector
from .smile_check import CAPABILITY as SMILE_CHECK_CAPABILITY, SmileCheckWorker
from .storage_guard import StorageGuard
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
    with process_lock(config), ExitStack() as command_gate:
        if os.getenv("PSYCODE_SUPERVISED") != "1":
            (state_root(config) / "stop.request").unlink(missing_ok=True)
        from .recovery import recover_local_state
        connectivity = ConnectivityJournal(config)
        storage = StorageGuard(config)
        storage_status = storage.check()
        if storage_status["must_stop"]:
            storage.release_for_close()
        collector = SmileCollector(config) if config.smile_source else None
        if collector:
            threading.Thread(target=collector.run, name="smile-collector", daemon=True).start()
        control = WebSocketControl(config)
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
        negotiated = False
        upload_queue = UploadQueue(FragmentStore(state_root(config) / "fragments"), BackendClient(effective))
        uploader = UploadWorker(upload_queue, connectivity=connectivity)
        uploader.start()
        heartbeat_stop = threading.Event()
        monitor_stop = threading.Event()
        smile_check_stop = None
        gate_held = False
        uses_update_gate = getattr(sys, "frozen", False)

        obs_stop = threading.Event()
        obs_lock = threading.Lock()
        obs_latest = {"state": "unknown", "sampled_at": None}

        def observed_obs_state():
            with obs_lock:
                sample = dict(obs_latest)
            if (sample["sampled_at"] is None or
                    time.monotonic() - sample["sampled_at"] > 15):
                return "unknown"
            return sample["state"]

        def publish_capture_observations():
            target = (state_root(config) / config.box_id /
                      "observations" / "current.json")
            while not obs_stop.is_set():
                controller = OBSController(config)
                physical = {
                    "state": "unavailable",
                    "recording": None,
                    "streaming": None,
                }
                try:
                    controller.connect()
                    status = controller.status()
                    recording = status["recording"]
                    streaming = status["streaming"]
                    if type(recording) is not bool or type(streaming) is not bool:
                        raise ValueError("AGENT_OBS_STATUS_INVALID")
                    physical = {
                        "state": "busy" if recording or streaming else "ready",
                        "recording": recording,
                        "streaming": streaming,
                    }
                except Exception:
                    pass
                finally:
                    try:
                        controller.disconnect()
                    except Exception:
                        pass

                sampled_at = time.monotonic()
                observed_at = datetime.now(timezone.utc).isoformat()
                with obs_lock:
                    obs_latest.update({
                        "state": physical["state"],
                        "sampled_at": sampled_at,
                    })

                coordinator = loop.coordinator
                runner = (
                    getattr(coordinator, "runner", None)
                    or getattr(coordinator, "_starting_runner", None)
                )
                try:
                    capture = runner.diagnostics() if runner else None
                except Exception:
                    capture = None

                supervisor_state = None
                supervisor = getattr(runner, "supervisor_session", None)
                if supervisor is not None:
                    try:
                        raw = json.loads(
                            supervisor.status_path.read_text(encoding="utf-8")
                        )
                        supervisor_state = {
                            key: raw.get(key) for key in (
                                "stop_state", "stop_reason",
                                "heartbeat_age_seconds", "observed_at",
                            )
                        }
                    except (OSError, ValueError, TypeError):
                        pass

                payload = {
                    "version": 1,
                    "box": config.box_id,
                    "observed_at": observed_at,
                    "observation_age_seconds": round(
                        time.monotonic() - sampled_at, 3
                    ),
                    "obs": physical,
                    "capturing": coordinator.session_id is not None,
                    "capture": capture,
                    "supervisor": supervisor_state,
                }
                # Los diagn?sticos simulados pueden contener objetos Mock.
                if capture is not None:
                    try:
                        json.dumps(capture, allow_nan=False)
                    except (TypeError, ValueError):
                        payload["capture"] = None

                if obs_stop.is_set():
                    return

                try:
                    atomic_write_json(target, payload)
                except (OSError, TypeError, ValueError):
                    pass

                obs_stop.wait(5)

        threading.Thread(
            target=publish_capture_observations,
            name="capture-observations",
            daemon=True,
        ).start()

        def monitor():
            nonlocal storage_status
            while not monitor_stop.wait(1):
                try:
                    storage_status = storage.check()
                except Exception:
                    storage_status = {"must_stop": True, "free_bytes": 0,
                                      "operational_code": "DISK_LOW"}
                local_stop = (state_root(config) / "stop.request").exists()

                if (getattr(config, "supervisor_enabled", False)
                        and loop is not None):
                    coordinator = loop.coordinator
                    runner = (
                        getattr(coordinator, "runner", None)
                        or getattr(coordinator, "_starting_runner", None)
                    )
                    supervisor = getattr(runner, "supervisor_session", None)

                    if (supervisor is not None
                            and not runner.capture_finished.is_set()):
                        try:
                            fault = getattr(runner, "pcm_watchdog_fault", None)
                            pcm = getattr(runner, "pcm_progress", None)

                            if pcm is not None and pcm.snapshot()["stalled"]:
                                fault = "AGENT_PCM_STALLED"

                            if fault:
                                runner.local_end_reason = "AGENT_INTERRUPTED"
                                runner.stop()

                            if runner.stop_event.is_set():
                                supervisor.request_stop(capture_fault=fault)
                            else:
                                supervisor.pulse()
                        except (OSError, RuntimeError):
                            runner.local_end_reason = "AGENT_INTERRUPTED"
                            runner.stop()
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
                    if loop is not None and loop.coordinator.runner is not None:
                        loop.coordinator.runner.local_end_reason = "DISK_LOW" if storage_status["must_stop"] else "SHUTDOWN"
                        loop.coordinator.runner.stop()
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
                    if control.connection is None or control._error is not None:
                        if gate_held and not loop.coordinator.capture_in_progress:
                            command_gate.close()
                            gate_held = False
                        control.close()
                        ready = control.open()
                        if SMILE_CHECK_CAPABILITY in ready["capabilities"] and smile_check_stop is None:
                            smile_check_stop = threading.Event()
                            worker = SmileCheckWorker(config, smile_check_stop, collector)
                            threading.Thread(target=worker.run, name="smile-check", daemon=True).start()
                        try:
                            connectivity.record("wss", True)
                        except Exception:
                            pass
                        effective = replace(config, audio_v2="audio.v2" in ready["capabilities"],
                            heartbeat_interval=float(ready["heartbeat_interval"]))
                        atomic_write_json(capability_path, {"version": 1, "box": config.box_id,
                            "backend_url": config.backend_url, "audio_v2": effective.audio_v2})
                        upload_queue.client.config = effective
                        loop.config = effective
                        loop.coordinator.config = effective
                        if not negotiated:
                            negotiated = True
                            loop.heartbeat_interval = effective.heartbeat_interval
                            from .recordings import inventory
                            inventory(config, cleanup=True)
                            def heartbeats():
                                while not heartbeat_stop.wait(loop.heartbeat_interval):
                                    try:
                                        if loop.coordinator.session_id is not None:
                                            loop.coordinator.heartbeat()
                                    except Exception:
                                        pass
                            threading.Thread(target=heartbeats, name="session-heartbeat", daemon=True).start()
                    loop.capture_allowed = not storage_status["must_stop"]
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
                    failures = 0
                    pending = len(FragmentStore(state_root(config) / "fragments").pending())
                    if time.monotonic() - getattr(control, "last_status", 0) > 30:
                        control.status(
                            obs=observed_obs_state(),
                            capturing=loop.coordinator.session_id is not None,
                            pending=pending,
                            free_bytes=storage_status["free_bytes"],
                            remaining_seconds=storage_status.get("remaining_seconds"),
                            smile_last_sync=collector.last_sync if collector else None,
                            operational_code=(
                                storage_status.get("operational_code", "")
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
                    stop.wait(config.control_tick_interval)
                except (ConnectionError, TimeoutError, OSError) as exc:
                    failures += 1
                    try:
                        connectivity.record("wss", False,
                            cause="TIMEOUT" if isinstance(exc, TimeoutError) else "CONNECTION_ERROR")
                    except Exception:
                        pass
                    # Una caída de red no revoca la ventana ya recibida.
                    ceiling = min(60.0, config.reconnect_max, 2 ** min(failures, 16))
                    stop.wait(random.uniform(ceiling / 2, ceiling))
                except ControlRejected:
                    raise
        finally:
            monitor_stop.set()
            obs_stop.set()
            heartbeat_stop.set()
            if smile_check_stop is not None:
                smile_check_stop.set()
            if collector:
                collector.stop.set()
            storage.release_for_close()
            if loop is not None:
                loop.coordinator.shutdown_after_control_failure()
            if uploader is not None:
                uploader.stop(timeout=2)
            control.close()
