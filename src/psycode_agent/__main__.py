"""CLI sin comandos manuales de inicio de captura."""
import argparse
import json
import signal
import threading
from dataclasses import replace
from pathlib import Path
from .config import AgentConfig, state_root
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
    parser.add_argument("action", choices=["run", "status", "diagnose", "recover", "retry-uploads", "inventory-recordings", "cleanup-recordings", "stop", "retry-smile"])
    args = parser.parse_args()
    config = AgentConfig.from_env()
    if args.action == "run":
        stop = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *args: stop.set())
        run(config, stop)
        return
    if args.action == "retry-smile":
        (state_root(config) / config.box_id / "smile" / "review-required").unlink(missing_ok=True)
        print("SMILE_RETRY_ENABLED")
        return
    if args.action == "stop":
        from .filesystem import open_private, private_directory
        import os
        root = state_root(config)
        private_directory(root)
        os.close(open_private(root / "stop.request", os.O_CREAT | os.O_WRONLY))
        print("STOP_REQUESTED")
        return
    journal = CommandJournal(state_root(config), config.box_id)
    store = FragmentStore(state_root(config) / "fragments")
    if args.action in {"status", "diagnose"}:
        result = {"box": config.box_id, "pending": len(store.pending()),
                  "recovery": journal.unresolved_sessions()}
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
            validate_config(config)
            control = WebSocketControl(config)
            try:
                # Reenviar ACK pendientes y negociar antes de tocar los manifiestos.
                ready = control.open()
                effective = replace(config, audio_v2="audio.v2" in ready["capabilities"])
                pending = store.pending()
                if not effective.audio_v2 and any("temporal" in item["metadata"] for item in pending):
                    raise RuntimeError("AUDIO_V2_NOT_NEGOTIATED")
                # Intervención explícita: nunca cambiar identidad ni bytes.
                for item in pending:
                    m = item["metadata"]
                    m["attempts"] = 0
                    m.pop("operational_status", None)
                    store._write_metadata(item["metadata_path"], m)
                print(UploadQueue(store, BackendClient(effective)).process_pending())
            finally:
                control.close()
            return
        # Recuperación conservadora: parar OBS, notificar interrupción, recibir
        # la orden real de detención y confirmar la secuencia generada.
        validate_config(config)
        control = WebSocketControl(config)
        try:
            control.open()
            controller = OBSController(config)
            controller.connect()
            controller.stop_capture()
            controller.disconnect()
            sessions = {r["session_id"] for r in journal.unresolved_sessions()}
            for sid in sessions:
                control.interrupted(config.box_id, UUID(sid))
            state = control.sync()
            for command in control.commands(config.box_id):
                if command.kind != "detencion":
                    continue
                saved = journal.get(command.command_id)
                if saved is None or saved["state"] == "prepared":
                    journal.prepare(command)
                    from datetime import datetime, timezone
                    journal.mark_executed(command, datetime.now(timezone.utc), store.last_sequence(command.session_id))
                saved = journal.get(command.command_id)
                control.acknowledge(config.box_id, command.command_id, last_sequence=saved["last_sequence"],
                                    occurred_at=instant(saved["occurred_at"]))
                journal.mark_acknowledged(command)
            print(json.dumps({"remaining": journal.unresolved_sessions()}))
        finally:
            control.close()

if __name__ == "__main__":
    main()
