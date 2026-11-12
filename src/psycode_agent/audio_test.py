"""Reproduce los clips incluidos con el perfil de fragmentación del agente."""

from contextlib import contextmanager, nullcontext, suppress
from dataclasses import replace
from datetime import datetime, timedelta
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread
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
DEMO_AUDIO_DIR = Path(__file__).with_name("demo_audio")
MAX_SECONDS = 600
CHUNK = 10 * SAMPLE_RATE
OVERLAP = SAMPLE_RATE
STEP = CHUNK - OVERLAP


class AudioTestError(Exception):
    pass


class PlaybackStopped(Exception):
    pass


def demo_audio_path(scenario: str) -> Path:
    if scenario not in SCENARIOS:
        raise AudioTestError("El escenario de prueba no está disponible.")
    path = DEMO_AUDIO_DIR / f"{scenario}.ogg"
    with path.open("rb") as stream:
        if stream.read(4) != b"OggS":
            raise AudioTestError("El audio de prueba incluido está dañado.")
    return path


def load_demo_audio(scenario: str, ffmpeg: Path) -> bytes:
    try:
        path = demo_audio_path(scenario)
        command = [
            str(ffmpeg), "-nostdin", "-loglevel", "error", "-xerror",
            "-protocol_whitelist", "file", "-f", "ogg", "-i", str(path.absolute()),
            "-t", str(MAX_SECONDS + 1), "-ac", "1", "-ar", str(SAMPLE_RATE),
            "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1",
        ]
        pcm = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             timeout=20, check=True,
                             creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0).stdout
    except (OSError, subprocess.SubprocessError):
        raise AudioTestError("No se pudo abrir el audio incluido. Repara la instalación de Psycode Agent.") from None
    if len(pcm) != MAX_SECONDS * SAMPLE_RATE * SAMPLE_WIDTH:
        raise AudioTestError("El audio de prueba incluido está dañado.")
    return pcm


@contextmanager
def _play_windows_audio(pcm, stop):
    import winsound

    with TemporaryDirectory(prefix="psycode-demo-") as directory:
        path = Path(directory) / "demo.wav"
        path.write_bytes(encode_wav(pcm))
        if stop.is_set():
            raise PlaybackStopped
        try:
            winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
        except RuntimeError:
            yield False
            return
        finished = Event()

        def watch_stop():
            while not finished.wait(0.05):
                if stop.is_set():
                    with suppress(RuntimeError):
                        winsound.PlaySound(None, 0)
                    return

        watcher = Thread(target=watch_stop, daemon=True)
        watcher.start()
        try:
            yield True
        finally:
            finished.set()
            watcher.join()
            with suppress(RuntimeError):
                winsound.PlaySound(None, 0)


def fragments(pcm, duration=10, overlap=1):
    if type(duration) is not int or not 10 <= duration <= MAX_SECONDS:
        raise AudioTestError("El servidor devolvió una duración de fragmento inválida.")
    if type(overlap) is not int or overlap not in (0, 1):
        raise AudioTestError("El servidor devolvió un solapamiento inválido.")
    chunk = duration * SAMPLE_RATE
    overlap_samples = overlap * SAMPLE_RATE
    step = chunk - overlap_samples
    total = len(pcm) // SAMPLE_WIDTH
    for sequence, start in enumerate(range(0, total, step)):
        end = min(start + chunk, total)
        new = start + (overlap_samples if sequence else 0)
        if end <= new:
            break
        yield sequence, encode_wav(pcm[start * SAMPLE_WIDTH:end * SAMPLE_WIDTH]), {
            "session_start_sample": start, "session_end_sample": end, "new_audio_start_sample": new,
            "sample_rate": SAMPLE_RATE, "chunk_samples": chunk, "overlap_samples": overlap_samples,
        }


FRAGMENT_LABELS = {
    "queued": "En cola",
    "analyzing": "En análisis",
    "no_signal": "Sin señal detectada",
    "signal": "Señal detectada",
    "indeterminate": "Indeterminado",
    "completed": "Analizado · resultado no disponible",
    "review": "Requiere revisión",
    "failed": "Análisis fallido",
}
FRAGMENT_REASONS = {
    "ANALYSIS_CONTEXT_LOST": "Falta el contexto de análisis",
    "CONTEXT_NOT_EVALUABLE": "Contexto insuficiente para evaluar",
    "FLOW_INTERRUPTED": "El procesamiento se interrumpió",
    "JEV_CONTEXT_LIMIT": "Se excedió el límite de contexto",
    "JEV_FAILED": "No se completó la clasificación",
    "JEV_SUBMISSION_UNCERTAIN": "Clasificación pendiente de confirmar",
    "NOTIFICATION_UNCERTAIN": "Entrega pendiente de confirmar",
    "PREVIOUS_FRAGMENT_FAILED": "Un fragmento anterior requiere revisión",
    "RETENTION_EXPIRED": "Venció el plazo de recuperación",
    "SPEECHMATICS_DELETE_PENDING": "Limpieza de la transcripción pendiente",
    "SPEECHMATICS_FAILED": "No se completó la transcripción",
    "SPEECHMATICS_UNCERTAIN": "Transcripción pendiente de confirmar",
    "TEXT_NOT_EVALUABLE": "Texto insuficiente para verificar la señal",
}


def _validate_fragment_details(data, chunk, overlap):
    details = data["fragments"]
    if not isinstance(details, list) or len(details) != data["accepted"]:
        raise ValueError
    finished = uncertain = 0
    for index, fragment in enumerate(details):
        start = index * (chunk - overlap)
        end = min(start + chunk, data["samples"])
        if (any(type(fragment[key]) is not int for key in ("sequence", "start_sample", "end_sample"))
                or (fragment["sequence"], fragment["start_sample"], fragment["end_sample"]) != (index, start, end)
                or fragment["status"] not in FRAGMENT_LABELS
                or ("reason" in fragment and not isinstance(fragment["reason"], str))):
            raise ValueError
        finished += fragment["status"] in {"no_signal", "signal", "indeterminate", "completed"}
        uncertain += fragment["status"] == "indeterminate"
    if (finished, uncertain) != (data["analyzed"], data["indeterminate"]):
        raise ValueError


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
    if response.status_code == 400 and method == "PUT" and identity["samples"] > 60 * SAMPLE_RATE:
        raise AudioTestError("El servidor requiere la actualización que habilita pruebas de diez minutos.")
    if response.status_code not in (200, 201):
        raise AudioTestError(f"El servidor no confirmó la prueba de audio (HTTP {response.status_code}).")
    try:
        payload = response.json()
        data = payload["data"]
        profile_keys = {"fragment_profile_version", "audio_chunk_duration", "audio_chunk_overlap"}
        overlap = SAMPLE_RATE
        if profile_keys.intersection(data):
            if (data.get("fragment_profile_version") not in (1, 2)
                    or type(data.get("fragment_profile_version")) is not int
                    or type(data.get("audio_chunk_duration")) is not int
                    or not 10 <= data["audio_chunk_duration"] <= max(10, (identity["samples"] + SAMPLE_RATE - 1) // SAMPLE_RATE)):
                raise ValueError
            if data["fragment_profile_version"] == 2:
                if type(data.get("audio_chunk_overlap")) is not int or data["audio_chunk_overlap"] != 0:
                    raise ValueError
                overlap = 0
            elif "audio_chunk_overlap" in data:
                raise ValueError
            duration = data["audio_chunk_duration"]
        else:
            duration = 10  # Servidor anterior: el diagnóstico usa el perfil legado.
        calculated = 1 + max(0, (identity["samples"] - overlap - 1) // (duration * SAMPLE_RATE - overlap))
        if expected is None:
            expected = calculated
        if calculated != expected or type(data["expected"]) is not int:
            raise ValueError
        started = datetime.fromisoformat(data["started_at"])
        accepted, analyzed, uncertain = (data[k] for k in ("accepted", "analyzed", "indeterminate"))
        if (payload["success"] is not True or any(data[k] != v for k, v in identity.items())
                or started.tzinfo is None or data["expected"] != expected
                or any(type(n) is not int for n in (accepted, analyzed, uncertain))
                or not 0 <= uncertain <= analyzed <= accepted <= expected
                or data["state"] not in {"receiving", "analyzing", "completed", "failed", "expired", "stopped"}
                or (data["state"] == "completed" and analyzed != expected)):
            raise ValueError
        alerts = data["alerts"]
        if not isinstance(alerts, list):
            raise ValueError
        for alert in alerts:
            if (type(alert["severity"]) is not int or not 1 <= alert["severity"] <= 3
                    or type(alert["start"]) not in (int, float) or not 0 <= alert["start"] <= MAX_SECONDS):
                raise ValueError
        if "fragments" in data:
            _validate_fragment_details(data, duration * SAMPLE_RATE, overlap)
    except (ValueError, TypeError, KeyError):
        raise AudioTestError("El servidor devolvió un estado de prueba inválido.") from None
    return started, data


def _fragment_time(sample, position):
    seconds, remainder = divmod(sample, SAMPLE_RATE)
    minutes, seconds = divmod(position + seconds, 60)
    fraction = f",{remainder * 1000 // SAMPLE_RATE:03d}" if remainder else ""
    return f"{minutes:02d}:{seconds:02d}{fraction}"


def _report(state, *, pending=False, position=0):
    heading = {
        "receiving": "Conexión autorizada · enviando audio de prueba",
        "analyzing": "Audio recibido · esperando transcripción y clasificación",
        "completed": "Prueba completada",
        "failed": "El análisis encontró un error",
        "expired": "Venció el plazo para enviar el audio",
        "stopped": "Prueba detenida",
    }[state["state"]]
    if pending:
        heading = "El servidor sigue analizando el audio"
    duration = state.get("audio_chunk_duration", 10)
    profile_note = (f"Duración configurada de fragmentos: {duration} s"
                    if "audio_chunk_duration" in state else
                    "Perfil de prueba del servidor anterior: 10 s; no aplica el ajuste operativo")
    text = (
        f"{heading}\n"
        f"{SCENARIOS[state['scenario']]}\n{profile_note}\n\n"
        f"Fragmentos aceptados: {state['accepted']}/{state['expected']}\n"
        f"Fragmentos analizados: {state['analyzed']}/{state['expected']}\n"
        f"Fragmentos con resultado indeterminado: {state['indeterminate']}\n"
        f"Alertas de prueba: {len(state['alerts'])}"
    )
    for alert in state["alerts"]:
        seconds = position + int(alert["start"])
        text += f"\n• Riesgo suicida · severidad {alert['severity']} · {seconds // 60:02d}:{seconds % 60:02d}"
    if state["state"] == "completed":
        if bool(state["alerts"]) != (state["scenario"] == "alerta") and not state["indeterminate"]:
            text += "\n\nEl resultado fue distinto al esperado para este escenario."
        elif state["indeterminate"] and not state["alerts"]:
            text += "\n\nEl análisis no pudo confirmar un resultado para todo el clip."
    if state.get("fragments"):
        rows = []
        for fragment in state["fragments"]:
            start = _fragment_time(fragment["start_sample"], position)
            end = _fragment_time(fragment["end_sample"], position)
            label = FRAGMENT_LABELS[fragment["status"]]
            reason = FRAGMENT_REASONS.get(fragment.get("reason"))
            detail = f" · {reason}" if reason else ""
            rows.append(f"{fragment['sequence'] + 1}. {start}–{end} · {label}{detail}")
        text += "\n\nResultados por fragmento\n" + "\n".join(rows)
    return text


def stream_test(config, pcm, scenario, report, client, *, stop=None, position=0, on_playback=None):
    test_id = uuid4()
    url = f"{config.backend_url}{BackendClient.AUDIO_TEST_ENDPOINT}/{test_id}?fragment_profile_version=2&fragment_details=1"
    samples = len(pcm) // SAMPLE_WIDTH
    expected = None
    identity = {"test_id": str(test_id), "box": config.box_id, "scenario": scenario, "samples": samples}

    def wait(seconds):
        if stop is None:
            sleep(seconds)
        elif stop.wait(seconds):
            raise PlaybackStopped

    if stop is not None and stop.is_set():
        return "Prueba detenida."
    try:
        started, state = _status(client, "PUT", url, identity, expected, json={"scenario": scenario, "samples": samples})
        expected = state["expected"]
        duration = state.get("audio_chunk_duration", 10)
        if "audio_chunk_duration" in state:
            identity.update(fragment_profile_version=state["fragment_profile_version"], audio_chunk_duration=duration)
            if state["fragment_profile_version"] == 2:
                identity["audio_chunk_overlap"] = state["audio_chunk_overlap"]
        playback = _play_windows_audio(pcm, stop) if on_playback is not None else nullcontext()
        with playback as audible:
            playback_start = monotonic()
            if on_playback is not None:
                on_playback(playback_start, audible)
            terminal = {"completed", "failed", "expired", "stopped"}
            report(_report(state, position=position))
            backend = BackendClient(config)
            for sequence, wav, temporal in fragments(pcm, duration, state.get("audio_chunk_overlap", 1)):
                available_at = playback_start + temporal["session_end_sample"] / SAMPLE_RATE
                wait(max(0, available_at - monotonic()))
                captured_at = started + timedelta(seconds=temporal["session_start_sample"] / SAMPLE_RATE)
                try:
                    backend.upload_test_fragment(client, wav, test_id, sequence, captured_at.isoformat(), temporal)
                except FragmentUploadError as exc:
                    raise AudioTestError(f"No se confirmó el fragmento de prueba {sequence + 1}. {exc}") from None
                wait(0)
                _, state = _status(client, "GET", url, identity, expected)
                if state["state"] in terminal:
                    return _report(state, position=position)
                report(_report(state, position=position))

            deadline = monotonic() + 180
            while monotonic() < deadline:
                wait(2)
                _, state = _status(client, "GET", url, identity, expected)
                if state["state"] in terminal:
                    return _report(state, position=position)
                report(_report(state, position=position))
            return _report(state, pending=True, position=position)
    except PlaybackStopped:
        try:
            _, state = _status(client, "DELETE", url, identity, expected)
        except AudioTestError:
            return "Reproducción detenida. Psycode no confirmó el cierre de la prueba."
        return _report(state, position=position)
    except (AudioTestError, OSError, RuntimeError):
        with suppress(AudioTestError):
            _status(client, "DELETE", url, identity, expected)
        raise


def run_audio_test(env_file, scenario, position, stop, report, on_playback):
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
    if not 0 <= position < MAX_SECONDS:
        raise AudioTestError("Elige un punto antes del final del clip.")
    pcm = load_demo_audio(scenario, binaries / "ffmpeg.exe")[position * SAMPLE_RATE * SAMPLE_WIDTH:]
    config = replace(config, http_timeout=min(config.http_timeout, 5), max_retries=min(config.max_retries, 2),
                     retry_backoff=min(config.retry_backoff, 1))
    with httpx.Client(headers={"Authorization": f"Agent {config.agent_token}"},
                      timeout=config.http_timeout, follow_redirects=False) as client:
        return stream_test(config, pcm, scenario, report, client, stop=stop, position=position, on_playback=on_playback)
