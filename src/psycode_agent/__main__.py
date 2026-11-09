"""CLI sin comandos manuales de inicio de captura."""
import argparse
import os
import json
import signal
import sys
import threading
from dataclasses import replace
from pathlib import Path
from datetime import datetime, timezone
from .config import AgentConfig, state_root
from .settings_file import read_settings
from .command_journal import CommandJournal
from .fragment_store import FragmentStore
from .runtime import run, process_lock, validate_config
from .control import WebSocketControl
from .obs_controller import OBSController
from .domain import Command
from .protocol import instant
from uuid import UUID


def main():
    parser = argparse.ArgumentParser(prog="psycode-agent")
    parser.add_argument("action", choices=["supervise", "resume-installation", "vincular", "run", "status", "diagnose", "recover", "retry-uploads", "inventory-recordings", "cleanup-recordings", "stop", "retry-smile"])
    parser.add_argument("--server", help="Dirección HTTPS del servidor para vincular")
    parser.add_argument("--env-file", default=os.getenv("PSYCODE_ENV_FILE", ".env"), help="Archivo privado de configuración")
    args = parser.parse_args()
    if args.action == "supervise":
        from .process_supervision import supervise
        stop = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *args: stop.set())
        supervise(args.env_file, stop)
        return
    if args.action == "resume-installation":
        from .pairing import resume_pairing
        resume_pairing(env_file=args.env_file)
        return
    if args.action == "vincular":
        from .pairing import pair_interactive, PairingError
        try:
            box = pair_interactive(server=args.server, env_file=args.env_file)
        except PairingError as exc:
            parser.exit(1, str(exc) + "\n")
        except OSError:
            parser.exit(1, "No se pudo guardar la vinculación. Comprueba HTTPS, permisos y vigencia del código; solicita uno nuevo si no se confirmó.\n")
        print(f"PC vinculado a {box}. Credencial guardada automáticamente en la configuración privada.")
        return
    if args.action == "run":
        from .pairing import resume_pairing, PairingError
        try:
            resume_pairing(env_file=args.env_file)
        except (PairingError, OSError):
            if not read_settings(args.env_file).get('PSYCODE_AGENT_TOKEN'):
                parser.exit(75, "Instalación pendiente de recuperar; reintentaremos automáticamente.\n")
    values = read_settings(args.env_file)
    if os.name == "nt" and getattr(sys, "frozen", False):
        from .windows_dependencies import capture_bin_dir
        binaries = capture_bin_dir(values)
    else:
        binaries = values.get('CAPTURE_BIN_DIR')
    if binaries:
        os.environ['PATH'] = str(Path(binaries).absolute()) + os.pathsep + os.environ.get('PATH', '')
    os.environ["PSYCODE_ENV_FILE"] = args.env_file
    config = AgentConfig.from_env()
    if args.action == "run":
        stop = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *args: stop.set())
        from .control import ControlRejected
        try:
            run(config, stop)
        except ControlRejected as exc:
            parser.exit(78 if str(exc) == 'CONTROL_HANDSHAKE_REJECTED' else 75,
                        "El servidor no autorizó la conexión o requiere revisión técnica.\n")
        return
    if args.action == "retry-smile":
        (state_root(config) / config.box_id / "smile" / "review-required").unlink(missing_ok=True)
        print("SMILE_RETRY_ENABLED")
        return
    if args.action == "stop":
        from .filesystem import open_private, private_directory
        root = state_root(config)
        private_directory(root)
        os.close(open_private(root / "stop.request", os.O_CREAT | os.O_WRONLY))
        print("STOP_REQUESTED")
        return
    journal = CommandJournal(state_root(config), config.box_id)
    store = FragmentStore(state_root(config) / "fragments")
    if args.action in {"status", "diagnose"}:
        from .storage_guard import StorageGuard
        result = {"box": config.box_id, "pending": len(store.pending()),
                  "recovery": journal.unresolved_sessions(), "storage": StorageGuard(config).check(),
                  "accepted_cleanup": store.cleanup}
        # Diagnósticos locales sin modificar el contrato de status WebSocket.
        observations_path = state_root(config) / config.box_id / "observations" / "current.json"
        try:
            observations = json.loads(observations_path.read_text(encoding="utf-8"))
            observed = datetime.fromisoformat(observations["observed_at"])
            if (not isinstance(observations, dict)
                    or observations.get("box") != config.box_id
                    or observed.tzinfo is None):
                raise ValueError("AGENT_OBSERVATIONS_INVALID")
            age = max(0.0, (datetime.now(timezone.utc) - observed).total_seconds())
            observations["observation_age_seconds"] = round(age, 3)
            observations["stale"] = age > 15
            result["capture_observations"] = observations
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            pass
        if args.action == "diagnose":
            import shutil
            result.update(ffmpeg=shutil.which("ffmpeg") is not None, ffprobe=shutil.which("ffprobe") is not None)
            controller = OBSController(config)
            try:
                controller.connect()
                result["obs"] = controller.status()
            except Exception:
                result["obs"] = "unavailable"
            finally:
                controller.disconnect()
        print(json.dumps(result))
        return
    with process_lock(config):
        if args.action in {"inventory-recordings", "cleanup-recordings"}:
            from .recordings import inventory
            if args.action == "cleanup-recordings":
                controller = OBSController(config)
                try:
                    controller.connect()
                    status = controller.status()
                    if (not isinstance(status, dict) or status.get("recording") is not False
                            or status.get("streaming") is not False):
                        raise RuntimeError("AGENT_OBS_NOT_IDLE")
                finally:
                    controller.disconnect()
            print(json.dumps(inventory(config, cleanup=args.action == "cleanup-recordings")))
            return
        if args.action == "retry-uploads":
            from .backend_client import BackendClient
            from .upload_queue import UploadQueue
            from .upload_worker import UploadWorker
            from .session_state import SessionState
            validate_config(config)
            control = WebSocketControl(config)
            try:
                # Reenviar ACK pendientes y negociar antes de tocar los manifiestos.
                ready = control.open()
                effective = replace(config, audio_v2="audio.v2" in ready["capabilities"])
                for local in SessionState(config).pending():
                    try:
                        store.recover_session(local["session_id"])
                    except Exception:
                        # Los dañados conservan evidencia; otras sesiones continúan.
                        continue
                pending = store.pending()
                if not effective.audio_v2 and any("temporal" in item["metadata"] for item in pending):
                    raise RuntimeError("AUDIO_V2_NOT_NEGOTIATED")
                # Intervención explícita: nunca cambiar identidad ni bytes.
                for item in pending:
                    m = item["metadata"]
                    m["attempts"] = 0
                    m.pop("operational_status", None)
                    store._write_metadata(item["metadata_path"], m)
                queue = UploadQueue(store, BackendClient(effective))
                worker = UploadWorker(queue)
                worker._sync_local_ends()
                print(queue.process_pending())
            finally:
                control.close()
            return
        # Reconcilia estado propio y OBS; nunca crea una autorización local.
        from .agent_loop import AgentLoop
        from .backend_client import BackendClient
        from .upload_queue import UploadQueue
        from .upload_worker import UploadWorker
        from .session_state import SessionState
        validate_config(config)
        control = WebSocketControl(config)
        try:
            ready = control.open()
            effective = replace(config, audio_v2="audio.v2" in ready["capabilities"])
            loop = AgentLoop(effective, control)
            loop.check_startup_recovery()
            # Permite enriquecer un fin desconocido después de una reparación explícita.
            for local in SessionState(config).pending():
                loop.coordinator._local_end(UUID(local["session_id"]))
            for command in control.commands(config.box_id):
                if command.kind == "detencion":
                    loop.coordinator.handle_command(command)
            worker = UploadWorker(UploadQueue(store, BackendClient(effective)))
            worker._sync_local_ends()
            print(json.dumps({"remaining": journal.unresolved_sessions()}))
        finally:
            control.close()

if __name__ == "__main__":
    main()
