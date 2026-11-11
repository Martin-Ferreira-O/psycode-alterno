"""Reproduce el audio de un clip local con el perfil de fragmentación del agente."""

from datetime import datetime, timedelta
import os
from pathlib import Path
import subprocess
from time import monotonic, sleep
from uuid import uuid4

import httpx

from .audio_chunker import SAMPLE_RATE, SAMPLE_WIDTH, encode_wav
from .backend_client import BackendClient, FragmentUploadError
from .config import AgentConfig
from .pairing import _validate_server
from .settings_file import read_settings
from .windows_dependencies import capture_bin_dir

SCENARIOS = {"neutral": "Sin alerta esperada", "alerta": "Con alerta esperada"}
CLIP_FORMATS = {".mp4": "mov", ".m4a": "mov", ".wav": "wav"}
MAX_SECONDS = 60
CHUNK = 10 * SAMPLE_RATE
OVERLAP = SAMPLE_RATE
STEP = CHUNK - OVERLAP


class AudioTestError(Exception):
    pass


def decode_clip(path: Path, ffmpeg: Path) -> bytes:
    demuxer = CLIP_FORMATS.get(path.suffix.lower())
    if not demuxer or not path.is_file():
        raise AudioTestError("Selecciona un clip local MP4, M4A o WAV.")
    command = [
        str(ffmpeg), "-nostdin", "-loglevel", "error", "-xerror",
        "-protocol_whitelist", "file", "-f", demuxer, "-i", str(path.absolute()),
        "-map", "0:a:0", "-vn", "-t", str(MAX_SECONDS + 1), "-ac", "1",
        "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1",
    ]
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=25, check=True,
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    except (OSError, subprocess.SubprocessError):
        raise AudioTestError("FFmpeg no pudo leer la pista de audio del clip.") from None
    pcm = result.stdout
    if not pcm or len(pcm) % SAMPLE_WIDTH:
        raise AudioTestError("El clip no contiene audio utilizable.")
    if len(pcm) > MAX_SECONDS * SAMPLE_RATE * SAMPLE_WIDTH:
        raise AudioTestError(f"Selecciona un clip de hasta {MAX_SECONDS} segundos.")
    return pcm


def fragments(pcm):
    total = len(pcm) // SAMPLE_WIDTH
    for sequence, start in enumerate(range(0, total, STEP)):
        end = min(start + CHUNK, total)
        new = start + (OVERLAP if sequence else 0)
        if end <= new:
            break
        yield sequence, encode_wav(pcm[start * SAMPLE_WIDTH:end * SAMPLE_WIDTH]), {
            "session_start_sample": start, "session_end_sample": end, "new_audio_start_sample": new,
            "sample_rate": SAMPLE_RATE, "chunk_samples": CHUNK, "overlap_samples": OVERLAP,
        }


def _status(client, method, url, identity, expected, **kwargs):
    for attempt in range(2):
        try:
            response = client.request(method, url, **kwargs)
        except httpx.RequestError:
            if attempt:
                raise AudioTestError("No se pudo conectar con el servidor de Psycode.") from None
            continue
        if response.status_code < 500:
            break
    if response.status_code in (404, 405):
        raise AudioTestError("El servidor no reconoce esta prueba de audio. Comprueba su versión.")
    if response.status_code in (401, 403):
        raise AudioTestError("El servidor no autorizó a este equipo para la prueba. Comprueba la vinculación.")
    if response.status_code == 409:
        raise AudioTestError("El servidor rechazó el inicio. Si hay una prueba en curso, espera y vuelve a intentar.")
    if response.status_code not in (200, 201):
        raise AudioTestError(f"El servidor no confirmó la prueba de audio (HTTP {response.status_code}).")
    try:
        payload = response.json()
        data = payload["data"]
        started = datetime.fromisoformat(data["started_at"])
        accepted, analyzed, uncertain = (data[k] for k in ("accepted", "analyzed", "indeterminate"))
        if (payload["success"] is not True or any(data[k] != v for k, v in identity.items())
                or started.tzinfo is None or data["expected"] != expected
                or any(type(n) is not int for n in (accepted, analyzed, uncertain))
                or not 0 <= uncertain <= analyzed <= accepted <= expected
                or data["state"] not in {"receiving", "analyzing", "completed", "failed", "expired"}
                or (data["state"] == "completed" and analyzed != expected)):
            raise ValueError
        alerts = data["alerts"]
        if not isinstance(alerts, list):
            raise ValueError
        for alert in alerts:
            if (type(alert["severity"]) is not int or not 1 <= alert["severity"] <= 3
                    or type(alert["start"]) not in (int, float) or not 0 <= alert["start"] <= MAX_SECONDS):
                raise ValueError
    except (ValueError, TypeError, KeyError):
        raise AudioTestError("El servidor devolvió un estado de prueba inválido.") from None
    return started, data


def _report(state, *, pending=False):
    heading = {
        "receiving": "Conexión autorizada · enviando audio de prueba",
        "analyzing": "Audio recibido · esperando transcripción y clasificación",
        "completed": "Prueba completada",
        "failed": "El análisis encontró un error",
        "expired": "Venció el plazo para enviar el audio",
    }[state["state"]]
    if pending:
        heading = "El servidor sigue analizando el audio"
    text = (
        f"{heading}\n"
        f"{SCENARIOS[state['scenario']]}\n\n"
        f"Fragmentos aceptados: {state['accepted']}/{state['expected']}\n"
        f"Fragmentos analizados: {state['analyzed']}/{state['expected']}\n"
        f"Fragmentos con resultado indeterminado: {state['indeterminate']}\n"
        f"Alertas de prueba: {len(state['alerts'])}"
    )
    for alert in state["alerts"]:
        text += f"\n• Riesgo suicida · severidad {alert['severity']} · {alert['start']:.1f} s"
    if state["state"] == "completed":
        if bool(state["alerts"]) != (state["scenario"] == "alerta") and not state["indeterminate"]:
            text += "\n\nEl resultado fue distinto al esperado para este escenario."
        elif state["indeterminate"] and not state["alerts"]:
            text += "\n\nEl análisis no pudo confirmar un resultado para todo el clip."
    return text


def stream_test(config, pcm, scenario, report, client):
    test_id = uuid4()
    url = f"{config.backend_url}{BackendClient.AUDIO_TEST_ENDPOINT}/{test_id}"
    samples = len(pcm) // SAMPLE_WIDTH
    chunks = list(fragments(pcm))
    identity = {"test_id": str(test_id), "box": config.box_id, "scenario": scenario, "samples": samples}
    started, state = _status(client, "PUT", url, identity, len(chunks),
                             json={"scenario": scenario, "samples": samples})
    playback_start = monotonic()
    report(_report(state))
    backend = BackendClient(config)
    for sequence, wav, temporal in chunks:
        available_at = playback_start + temporal["session_end_sample"] / SAMPLE_RATE
        sleep(max(0, available_at - monotonic()))
        captured_at = started + timedelta(seconds=temporal["session_start_sample"] / SAMPLE_RATE)
        try:
            backend.upload_test_fragment(client, wav, test_id, sequence, captured_at.isoformat(), temporal)
        except FragmentUploadError as exc:
            raise AudioTestError(f"No se confirmó el fragmento de prueba {sequence + 1}. {exc}") from None
        _, state = _status(client, "GET", url, identity, len(chunks))
        if state["state"] in {"completed", "failed", "expired"}:
            return _report(state)
        report(_report(state))

    deadline = monotonic() + 180
    while monotonic() < deadline:
        sleep(2)
        _, state = _status(client, "GET", url, identity, len(chunks))
        if state["state"] in {"completed", "failed", "expired"}:
            return _report(state)
        report(_report(state))
    return _report(state, pending=True)


def run_audio_test(env_file, clip, scenario, report):
    try:
        values = read_settings(env_file)
        config = AgentConfig.from_values(values)
        _validate_server(config.backend_url)
        if not config.agent_token:
            raise ValueError
    except (OSError, ValueError):
        raise AudioTestError("Vincula el equipo con Psycode antes de iniciar la prueba.") from None
    binaries = capture_bin_dir(values)
    if binaries is None:
        raise AudioTestError("FFmpeg no está disponible. Repara la instalación de Psycode Agent.")
    pcm = decode_clip(clip, binaries / "ffmpeg.exe")
    with httpx.Client(headers={"Authorization": f"Agent {config.agent_token}"},
                      timeout=config.http_timeout, follow_redirects=False) as client:
        return stream_test(config, pcm, scenario, report, client)
