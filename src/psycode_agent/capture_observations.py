"""Diagnóstico local de la captura para el asistente y la CLI."""

import json
from datetime import datetime, timezone

from .filesystem import atomic_write_json


FAULT_LABELS = {
    "AGENT_PCM_STALLED": "Dejaron de llegar muestras del micrófono",
    "MICROPHONE_NO_AUDIO": "El micrófono no entregó las primeras muestras",
    "MICROPHONE_DISCONTINUITY": "Se detectó un salto en el flujo de audio",
    "MICROPHONE_CAPTURE_FAILED": "Falló el proceso de captura",
    "LOCAL_CAPTURE_FAILED": "Falló el procesamiento local del audio",
    "DISK_LOW": "Espacio insuficiente para guardar audio",
    "START_ACK_REJECTED": "El servidor rechazó la confirmación del inicio",
}


def read_observation(root, box):
    try:
        path = root / box / "observations" / "current.json"
        result = json.loads(path.read_text(encoding="utf-8"))
        observed = datetime.fromisoformat(result["observed_at"])
        if result.get("box") != box or observed.tzinfo is None:
            return None
        age = (datetime.now(timezone.utc) - observed).total_seconds()
        result["observation_age_seconds"] = round(max(0.0, age), 3)
        result["stale"] = age > 15 or age < -15
        return result
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def record_fault(root, box, session_id, code, *, fault_detail=None):
    if code not in FAULT_LABELS:
        raise ValueError("CAPTURE_FAULT_INVALID")
    data = {
        "version": 1, "box": box, "session_id": str(session_id),
        "code": code, "observed_at": datetime.now(timezone.utc).isoformat(),
    }
    if fault_detail is not None:
        data["fault_detail"] = fault_detail
    atomic_write_json(root / box / "observations" / "last-fault.json", data)


def read_last_fault(root, box):
    try:
        path = root / box / "observations" / "last-fault.json"
        fault = json.loads(path.read_text(encoding="utf-8"))
        if fault.get("box") == box and fault.get("code") in FAULT_LABELS:
            return fault
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return None


def capture_indicator(observation):
    if observation is None or observation.get("stale"):
        return "error", "Sin estado reciente del agente"
    capture = observation.get("capture")
    capture = capture if isinstance(capture, dict) else {}
    fault = capture.get("watchdog_fault") or observation.get("capture_fault")
    if isinstance(fault, str) and fault in FAULT_LABELS:
        return "error", FAULT_LABELS[fault]
    if observation.get("storage_blocked") is True:
        return "error", FAULT_LABELS["DISK_LOW"]
    state = capture.get("capture_state")
    if state == "active":
        if capture.get("authorization_confirmed"):
            return "recording", "Grabando"
        return "waiting", "Capturando · confirmación de inicio pendiente"
    if state == "waiting_audio":
        return "waiting", "Esperando muestras del micrófono"
    if state == "stop_requested":
        return "waiting", "Finalizando captura"
    return "idle", "En espera de una sesión"
