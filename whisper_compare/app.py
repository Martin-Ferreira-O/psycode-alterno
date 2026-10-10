import asyncio
from contextlib import asynccontextmanager
import csv
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import struct
import time
import uuid
from urllib.parse import urlsplit
from typing import Literal

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import ClientDisconnect

from .engine import MAX_SECONDS, MODELS, RATE, SETTINGS, Segmenter, executor_barrier
from .metrics import evaluate
from .analysis import AnalysisPool, SessionAnalysis, safe_csv
from .matrix import load_matrix
from .video import MAX_VIDEO_BYTES, VIDEO_FORMATS, VideoError, next_packet, pcm_packets
from .video_history import VideoHistory

ROOT = Path(__file__).resolve().parent.parent
RUNTIME = Path(os.environ.get("HABLA_RUNTIME_DIR", str(ROOT / ".runtime"))).resolve()
BACKEND = "speechmatics-jev"
if os.environ.get("HABLA_BACKEND", BACKEND) != BACKEND:
    raise ValueError("Esta rama ejecuta únicamente el backend speechmatics-jev; usa la otra rama para cambiar propuesta")
from .providers.speechmatics import SpeechmaticsPool
POOL = SpeechmaticsPool()
ANALYSIS = AnalysisPool(remote=BACKEND == "speechmatics-jev")
sessions = {}
loading_tasks = set()
TTL = 30 * 60


def history_enabled():
    return os.environ.get("HABLA_VIDEO_HISTORY_ENABLED", "1") == "1"


def video_history():
    return VideoHistory(RUNTIME / "video-history.sqlite3")


def preserve_provider_jobs(directory):
    for journal in directory.glob("speechmatics-*.json"):
        record = json.loads(journal.read_text())
        if record["state"] in {"submitted", "submitting", "uncertain", "delete_pending"}:
            recovery = RUNTIME / "provider-jobs"
            recovery.mkdir(exist_ok=True, mode=0o700)
            journal.replace(recovery / f"{directory.name}-{journal.name}")


class Session:
    def __init__(self, analysis_enabled=False, source="video", video_suffix=None, video_size=0, video_name="Video de prueba", case_id=None):
        self.id = uuid.uuid4().hex
        self.case_id = case_id or f"case-{self.id}"
        self.completed_elapsed_seconds = None
        self.failed_transcription_seconds = 0.0
        self.directory = RUNTIME / self.id
        self.directory.mkdir(parents=True, mode=0o700)
        self.path = self.directory / "audio.pcm"
        self.audio = self.path.open("wb", buffering=0)
        self.samples = 0
        self.started_at = time.monotonic()
        self.queued_at = {}
        self.segmenter = Segmenter()
        self.results = {key: [] for key in MODELS}
        self.errors = {}
        self.processed = {key: 0.0 for key in MODELS}
        self.queues = {key: asyncio.Queue(maxsize=8 if source == "video" else 64 if hasattr(POOL, "settings") else 0) for key in MODELS}
        self.workers = [asyncio.create_task(self.worker(key)) for key in MODELS]
        self.socket = None
        self.send_lock = asyncio.Lock()
        self.source = source
        self.video_suffix = video_suffix
        self.video_size = video_size
        self.video_name = video_name
        self.video_hash = None
        self.history_task = None
        self.history_saved = False
        self.classify_task = None
        self.has_audio = True
        self.saved_configuration = None
        self.uploaded_bytes = 0
        self.upload_started = False
        self.upload_task = None
        self.video_task = None
        self.state = "uploading" if source == "video" else "processing"
        self.reason = None
        self.last_seen = time.monotonic()
        self.reference = None
        self.metrics = None
        self.closed = False
        self.analysis = SessionAnalysis(self, ANALYSIS, analysis_enabled)

    def snapshot(self):
        duration = self.samples / RATE
        model_states = {}
        for key in MODELS:
            inference = sum(item["inference_seconds"] for item in self.results[key])
            done = self.processed[key]
            model_states[key] = {
                "state": "error" if key in self.errors else "complete" if self.state in {"complete", "partial"} and self.queues[key].empty() and done >= duration else "processing",
                "error": self.errors.get(key), "processed_seconds": done,
                "pending_seconds": max(0, duration - done), "inference_seconds": inference,
                "rtf": inference / done if done else None,
                "text": " ".join(item["text"] for item in self.results[key] if item["text"]),
            }
        configuration = {"models": MODELS, "device": "cpu", "compute_type": "int8",
                         "threads_per_model": 4, "sample_rate": RATE, **SETTINGS}
        if hasattr(POOL, "settings"):
            configuration = {**POOL.settings.public(), "models": {"large": f"speechmatics-{POOL.settings.model}"},
                             "backend": "speechmatics-jev", "segmentation": "prototype-15-30s-overlap-2s"}
        configuration["backend"] = BACKEND
        analysis_snapshot = self.analysis.snapshot()
        elapsed = time.monotonic() - self.started_at
        if self.completed_elapsed_seconds is None and self.state in {"complete", "partial"} and analysis_snapshot["state"] in {"complete", "partial", "disabled"}:
            self.completed_elapsed_seconds = elapsed
        return {"case_id": self.case_id,
                "timings": {"total_elapsed_seconds": self.completed_elapsed_seconds if self.completed_elapsed_seconds is not None else elapsed,
                            "failed_transcription_seconds": self.failed_transcription_seconds},
                "id": self.id, "state": self.state, "reason": self.reason, "duration": duration,
                "source": self.source, "name": self.video_name, "errors": dict(self.errors),
                "audio_available": self.has_audio,
                "history": {"enabled": history_enabled(), "sha256": self.video_hash, "saved": self.history_saved},
                "video": {"uploaded_bytes": self.uploaded_bytes, "size_bytes": self.video_size} if self.source == "video" else None,
                "analysis": analysis_snapshot,
                "models": model_states, "metrics": self.metrics,
                "configuration": self.saved_configuration or configuration}

    async def emit(self, event):
        if self.socket:
            async with self.send_lock:
                try:
                    await asyncio.wait_for(self.socket.send_json(event), timeout=3)
                except (RuntimeError, OSError, asyncio.TimeoutError, WebSocketDisconnect):
                    pass

    async def worker(self, key):
        while True:
            chunk = await self.queues[key].get()
            work_started = None
            try:
                if key not in self.errors and not self.closed:
                    queue_wait = time.monotonic() - self.queued_at.pop((key, chunk.id), time.monotonic())
                    work_started = time.monotonic()
                    result = await asyncio.get_running_loop().run_in_executor(
                        POOL.executors[key], POOL.transcribe, key, self.path, chunk)
                    if not self.closed:
                        result.setdefault("timings", {}).update(queue_wait_seconds=queue_wait,
                            server_elapsed_seconds=time.monotonic() - self.started_at)
                        if result.get("provider_cleanup") == "delete_pending":
                            self.errors["cleanup"] = "Borrado remoto pendiente; revisa el trabajo de Speechmatics."
                        self.results[key].append(result)
                        for word in result.get("words", []):
                            if word.get("speaker"):
                                self.analysis.roles.setdefault(word["speaker"], "unknown")
                        self.processed[key] = chunk.end / RATE
                        if key == "large":
                            # File decoding can outrun classification. Apply backpressure
                            # instead of silently dropping intervals from a long video.
                            while self.source == "video" and self.analysis.queue.full() and not self.closed:
                                await asyncio.sleep(.05)
                            self.analysis.enqueue(result)
                        await self.emit({"type": "result", "model": key, "result": result})
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if work_started is not None:
                    self.failed_transcription_seconds += time.monotonic() - work_started
                from .providers.http import ProviderError
                detail = str(exc) if isinstance(exc, ProviderError) else type(exc).__name__
                self.errors[key] = f"Transcripción no disponible ({detail}). Revisión manual necesaria."
            finally:
                self.queues[key].task_done()
                self.update_completion()
                if not self.closed:
                    await self.persist_history()
                    await self.emit({"type": "status", **self.snapshot()})

    def update_completion(self):
        if self.state == "processing" and all(q._unfinished_tasks == 0 for q in self.queues.values()):
            self.state = "complete" if not self.errors else "partial"




    async def enqueue_video(self, chunks):
        for chunk in chunks:
            for key, queue in self.queues.items():
                self.queued_at[(key, chunk.id)] = time.monotonic()
                await queue.put(chunk)

    def finish_video(self, error=None):
        if error:
            self.errors["video"] = error
        if not self.audio.closed:
            self.audio.close()
        self.state = "processing"
        self.update_completion()

    async def persist_history(self, force=False):
        if not history_enabled() or not self.video_hash or self.state not in {"complete", "partial"}:
            return
        if self.history_task and not self.history_task.done():
            await asyncio.shield(self.history_task)
        if self.history_saved and not force:
            return
        configuration = copy.deepcopy(self.snapshot()["configuration"])
        results, roles = copy.deepcopy(self.results), dict(self.analysis.roles)
        complete = not any(key in self.errors for key in ("large", "video")) and self.processed["large"] >= self.samples / RATE
        async def save():
            try:
                await asyncio.to_thread(video_history().save, self.video_hash, self.video_name,
                    self.video_size, self.samples / RATE, "complete" if complete else "partial",
                    configuration, results, roles)
                self.history_saved = True
                self.errors.pop("history", None)
            except Exception:
                self.errors["history"] = "No se pudo guardar el registro SQLite. Puedes exportar los resultados y reintentar."
        self.history_task = asyncio.create_task(save())
        await asyncio.shield(self.history_task)

    async def classify_saved(self, results):
        try:
            for result in results:
                self.analysis.queued_at[result["id"]] = time.monotonic()
                await self.analysis.queue.put(result)
            self.state = "complete"
            await self.emit({"type": "status", **self.snapshot()})
        except asyncio.CancelledError:
            raise

    async def process_video(self, path):
        iterator = pcm_packets(path, self.video_suffix, MAX_SECONDS)
        pending_read = None
        last_status = 0
        try:
            self.state = "decoding"
            await self.emit({"type": "status", **self.snapshot()})
            while not self.closed:
                pending_read = asyncio.create_task(asyncio.to_thread(next_packet, iterator))
                data = await asyncio.shield(pending_read)
                pending_read = None
                if data is None:
                    break
                self.audio.write(data)
                self.samples += len(data) // 2
                await self.enqueue_video(self.segmenter.feed(data))
                self.last_seen = time.monotonic()
                if time.monotonic() - last_status > .5:
                    await self.emit({"type": "status", **self.snapshot()})
                    last_status = time.monotonic()
            await self.enqueue_video(self.segmenter.finish())
            self.finish_video()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Never include decoder messages: they can contain paths or media metadata.
            message = str(exc) if isinstance(exc, VideoError) else "No se pudo decodificar el video. Comprueba el formato y la pista de audio."
            await self.enqueue_video(self.segmenter.finish())
            self.finish_video(message)
        finally:
            if pending_read:
                await asyncio.gather(pending_read, return_exceptions=True)
            await asyncio.to_thread(iterator.close)
            path.unlink(missing_ok=True)
            if not self.closed:
                await self.persist_history()
                await self.emit({"type": "status", **self.snapshot()})

    async def dispose(self):
        self.closed = True
        for task in (self.upload_task, self.video_task, self.classify_task):
            if task and task is not asyncio.current_task() and not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        if self.history_task:
            await asyncio.gather(self.history_task, return_exceptions=True)
        if not self.audio.closed:
            self.audio.close()
        for worker in self.workers:
            worker.cancel()
        await asyncio.gather(*self.workers, return_exceptions=True)
        await self.analysis.dispose()
        # Drain executor work before removing any file it may still be reading.
        await asyncio.gather(*(asyncio.get_running_loop().run_in_executor(executor, executor_barrier)
                               for executor in POOL.executors.values()))
        preserve_provider_jobs(self.directory)
        shutil.rmtree(self.directory, ignore_errors=True)


async def cleanup_loop():
    while True:
        await asyncio.sleep(30)
        for key, session in list(sessions.items()):
            busy = any(task and not task.done() for task in (session.upload_task, session.video_task, session.classify_task, session.history_task))
            if session.socket is None and not busy and time.monotonic() - session.last_seen > TTL:
                await session.dispose()
                sessions.pop(key, None)


@asynccontextmanager
async def lifespan(app):
    # A file lock prevents a second server from deleting an active session.
    import fcntl
    RUNTIME.mkdir(exist_ok=True)
    lock = (RUNTIME / "server.lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        raise RuntimeError("Ya hay una instancia de la web en ejecución.")
    for item in RUNTIME.iterdir():
        if item.is_dir() and len(item.name) == 32:
            preserve_provider_jobs(item)
            shutil.rmtree(item)
    cleaner = asyncio.create_task(cleanup_loop())
    try:
        yield
    finally:
        cleaner.cancel()
        await asyncio.gather(cleaner, return_exceptions=True)
        for session in list(sessions.values()):
            await session.dispose()
        sessions.clear()
        await asyncio.gather(*loading_tasks, return_exceptions=True)
        await ANALYSIS.close()
        POOL.close()
        lock.close()


app = FastAPI(title="Habla · Análisis de videos", lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "[::1]"])


def valid_origin(origin, host):
    if not origin:
        return False
    parsed = urlsplit(origin)
    return parsed.scheme == "http" and parsed.netloc == host and parsed.hostname in {"localhost", "127.0.0.1", "::1"}


@app.middleware("http")
async def protect_local(request: Request, call_next):
    origin = request.headers.get("origin")
    if (origin and not valid_origin(origin, request.headers.get("host"))) or request.headers.get("sec-fetch-site") == "cross-site":
        return Response("Origen no permitido", status_code=403)
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; media-src 'self' blob:; img-src 'self' data:; frame-ancestors 'none'"
    return response


def get_session(id):
    session = sessions.get(id)
    if not session or session.closed:
        raise HTTPException(404, "La sesión ya no está disponible.")
    session.last_seen = time.monotonic()
    return session


@app.get("/api/status")
async def status():
    return {"models": POOL.status, "ready": all(s["state"] == "ready" for s in POOL.status.values()),
            "analysis_models": ANALYSIS.status, "analysis_available": ANALYSIS.available,
            "analysis_preparing": ANALYSIS.preparing,
            "session_id": next(iter(sessions), None), "backend": BACKEND,
            "configuration": POOL.settings.public() if hasattr(POOL, "settings") else {"provider": "local"},
            "video_limits": {"max_bytes": MAX_VIDEO_BYTES, "max_seconds": MAX_SECONDS,
                             "extensions": list(VIDEO_FORMATS)}, "video_history_enabled": history_enabled()}


@app.post("/api/models/prepare")
async def prepare():
    for key in MODELS:
        if POOL.status[key]["state"] in {"idle", "error"}:
            POOL.status[key] = {"state": "loading", "message": "Preparando transcriptor…"}
            task = asyncio.create_task(asyncio.to_thread(POOL.load, key))
            loading_tasks.add(task)
            task.add_done_callback(loading_tasks.discard)
    return await status()


class SessionOptions(BaseModel):
    case_id: str | None = Field(default=None, min_length=1, max_length=128, pattern=r"^\S(?:.*\S)?$")
    analysis_enabled: bool = False
    source: Literal["video"] = "video"
    video_suffix: str | None = None
    video_size: int = Field(default=0, ge=0, le=MAX_VIDEO_BYTES)
    video_name: str = Field(default="Video de prueba", max_length=255)


@app.post("/api/analysis/prepare")
async def prepare_analysis():
    if sessions:
        raise HTTPException(409, "Prepara el análisis antes de iniciar una sesión.")
    if not ANALYSIS.preparing:
        ANALYSIS.preparing = True
        task = asyncio.create_task(ANALYSIS.prepare())
        loading_tasks.add(task)
        task.add_done_callback(loading_tasks.discard)
    return await status()


@app.get("/api/analysis/matrix")
async def matrix():
    return load_matrix()


@app.post("/api/sessions", status_code=201)
async def create_session(options: SessionOptions):
    if sessions:
        raise HTTPException(409, "Exporta y descarta la sesión anterior antes de iniciar otra.")
    if not all(s["state"] == "ready" for s in POOL.status.values()):
        raise HTTPException(409, "Primero prepara el transcriptor.")
    if ANALYSIS.preparing:
        raise HTTPException(409, "Espera a que termine la preparación del análisis.")
    enabled = bool(options and options.analysis_enabled)
    if enabled and not ANALYSIS.available:
        raise HTTPException(409, "Prepara los modelos de análisis primero.")
    source = options.source
    if source == "video" and (options.video_suffix not in VIDEO_FORMATS or not options.video_size):
        raise HTTPException(422, "Selecciona un video compatible, no vacío y de hasta 2 GB.")
    session = Session(analysis_enabled=enabled, source=source,
                      video_suffix=options.video_suffix if options else None,
                      video_size=options.video_size if options else 0,
                      video_name=Path(options.video_name).name if options else "Video de prueba",
                      case_id=options.case_id)
    sessions[session.id] = session
    return session.snapshot()


@app.put("/api/sessions/{id}/video", status_code=202)
async def upload_video(id: str, request: Request):
    session = get_session(id)
    if session.source != "video" or session.state != "uploading" or session.upload_started:
        raise HTTPException(409, "Esta sesión no admite otra carga. Crea una nueva para reintentar.")
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/octet-stream":
        raise HTTPException(415, "Envía el archivo de video como application/octet-stream.")
    session.upload_started = True
    session.upload_task = asyncio.current_task()
    path = session.directory / "video.upload"
    digest = hashlib.sha256()
    last_status = 0
    try:
        with path.open("wb") as target:
            async for data in request.stream():
                if session.closed:
                    raise HTTPException(410, "La sesión se descartó.")
                if session.uploaded_bytes + len(data) > min(MAX_VIDEO_BYTES, session.video_size):
                    raise HTTPException(413, "El archivo supera el tamaño permitido o declarado.")
                # Stream to disk; never buffer an entire video in application memory.
                for offset in range(0, len(data), 65536):
                    target.write(data[offset:offset + 65536])
                digest.update(data)
                session.uploaded_bytes += len(data)
                session.last_seen = time.monotonic()
                if time.monotonic() - last_status > .25:
                    await session.emit({"type": "status", **session.snapshot()})
                    last_status = time.monotonic()
        if session.uploaded_bytes != session.video_size:
            raise HTTPException(422, "La carga quedó incompleta. Vuelve a subir el video en una sesión nueva.")
    except (Exception, asyncio.CancelledError) as exc:
        path.unlink(missing_ok=True)
        session.finish_video("Carga interrumpida o inválida; no se analizó el archivo incompleto.")
        if isinstance(exc, ClientDisconnect):
            raise HTTPException(400, "La carga se interrumpió.") from None
        raise
    finally:
        session.upload_task = None
    session.state = "decoding"
    session.video_hash = digest.hexdigest()
    session.video_task = asyncio.create_task(session.process_video(path))
    return session.snapshot()


@app.get("/api/videos")
async def saved_videos():
    try:
        return {"enabled": history_enabled(), "videos": await asyncio.to_thread(video_history().list) if history_enabled() else []}
    except Exception:
        raise HTTPException(503, "No se pudo leer el registro SQLite.") from None


async def saved_video(sha256):
    if not history_enabled():
        raise HTTPException(409, "Registro SQLite desactivado.")
    try:
        record = await asyncio.to_thread(video_history().get, sha256)
    except ValueError:
        raise HTTPException(422, "Hash de video inválido.") from None
    except Exception:
        raise HTTPException(503, "No se pudo leer el registro SQLite.") from None
    if not record:
        raise HTTPException(404, "Video guardado no disponible.")
    return record


@app.get("/api/videos/{sha256}")
async def video_record(sha256: str):
    return await saved_video(sha256)


@app.delete("/api/videos/{sha256}")
async def delete_video_record(sha256: str):
    await saved_video(sha256)
    # Do not let an active session recreate a record immediately after deletion.
    if any(session.video_hash == sha256 and not session.closed for session in sessions.values()):
        raise HTTPException(409, "Quita primero la sesión activa de ese video; luego borra su registro.")
    try:
        await asyncio.to_thread(video_history().delete, sha256)
    except Exception:
        raise HTTPException(503, "No se pudo borrar el registro SQLite.") from None
    return {"deleted": True}


@app.post("/api/sessions/{id}/save")
async def save_video_session(id: str):
    session = get_session(id)
    if session.state not in {"complete", "partial"}:
        raise HTTPException(409, "Espera a que termine la transcripción.")
    await session.persist_history(force=True)
    return session.snapshot()


@app.post("/api/videos/{sha256}/classify", status_code=201)
async def classify_record(sha256: str):
    if sessions:
        raise HTTPException(409, "Termina y quita la sesión activa antes de clasificar un registro.")
    if BACKEND != "speechmatics-jev" or not ANALYSIS.available or ANALYSIS.preparing:
        raise HTTPException(409, "Prepara JEV en modo Speechmatics + JEV antes de clasificar texto guardado.")
    record = await saved_video(sha256)
    if sessions:
        raise HTTPException(409, "Ya existe una sesión activa.")
    if record["transcription_state"] != "complete":
        raise HTTPException(409, "La transcripción guardada está incompleta. Revisa el video antes de clasificarlo.")
    session = Session(True, source="history", video_size=record["size_bytes"], video_name=record["name"])
    session.audio.close()
    session.has_audio = False
    session.video_hash = sha256
    session.history_saved = True
    session.results = record["results"]
    session.saved_configuration = record["configuration"]
    session.samples = round(record["duration"] * RATE)
    session.processed["large"] = record["duration"]
    session.analysis.roles.update(record["roles"])
    session.state = "processing"
    sessions[session.id] = session
    session.classify_task = asyncio.create_task(session.classify_saved(session.results["large"]))
    return {**session.snapshot(), "results": session.results}


@app.get("/api/sessions/{id}")
async def session_state(id: str):
    session = get_session(id)
    return {**session.snapshot(), "results": session.results, "reference": session.reference}


@app.get("/api/sessions/{id}/analysis")
async def analysis_state(id: str):
    return get_session(id).analysis.snapshot(include_items=True)


class RoleAssignment(BaseModel):
    role: Literal["patient", "therapist", "unknown", "mixed"]


@app.put("/api/videos/{sha256}/speakers/{speaker}")
async def assign_saved_speaker(sha256: str, speaker: str, assignment: RoleAssignment):
    await saved_video(sha256)
    active_session = next((session for session in sessions.values() if session.video_hash == sha256), None)
    if active_session:
        if active_session.state not in {"complete", "partial"}:
            raise HTTPException(409, "Espera a que termine el video para editar el registro guardado.")
        if speaker not in active_session.analysis.roles:
            raise HTTPException(404, "Voz no disponible")
        active_session.analysis.roles[speaker] = assignment.role
        await active_session.analysis.publish()
        await active_session.persist_history(force=True)
        return await saved_video(sha256)
    try:
        changed = await asyncio.to_thread(video_history().assign_role, sha256, speaker, assignment.role)
    except Exception:
        raise HTTPException(503, "No se pudo guardar el rol en SQLite.") from None
    if not changed:
        raise HTTPException(404, "Voz no disponible")
    return await saved_video(sha256)


@app.put("/api/sessions/{id}/speakers/{speaker}")
async def assign_speaker(id: str, speaker: str, assignment: RoleAssignment):
    analysis = get_session(id).analysis
    if speaker not in analysis.roles:
        raise HTTPException(404, "Voz no disponible")
    analysis.roles[speaker] = assignment.role
    await analysis.publish()
    await get_session(id).persist_history(force=True)
    return analysis.snapshot(include_items=True)


@app.put("/api/sessions/{id}/analysis/intervals/{interval}/role")
async def assign_interval(id: str, interval: str, assignment: RoleAssignment):
    analysis = get_session(id).analysis
    item = next((x for x in analysis.items if x["id"] == interval), None)
    if item is None:
        raise HTTPException(404, "Intervalo no disponible")
    item["role_override"] = assignment.role
    await analysis.publish()
    return analysis.snapshot(include_items=True)


class Review(BaseModel):
    state: Literal["pending", "confirmed", "dismissed", "corrected"]
    category_id: str | None = Field(default=None, max_length=20)


@app.put("/api/sessions/{id}/analysis/findings/{finding}")
async def review_finding(id: str, finding: str, review: Review):
    analysis = get_session(id).analysis
    candidate = next((c for item in analysis.items for c in item["candidates"] if c["id"] == finding), None)
    if candidate is None:
        raise HTTPException(404, "Hallazgo no disponible")
    categories = {c["id"] for c in load_matrix()["categories"]}
    if review.state == "corrected" and review.category_id not in categories:
        raise HTTPException(422, "Selecciona una categoría de la matriz")
    candidate["review"] = review.state
    candidate["correction"] = review.category_id if review.state == "corrected" else None
    await analysis.publish()
    return analysis.snapshot(include_items=True)




@app.delete("/api/sessions/{id}")
async def delete_session(id: str):
    session = get_session(id)
    if session.socket:
        await session.socket.close(code=1000)
    await session.dispose()
    sessions.pop(id, None)
    return {"deleted": True}


@app.websocket("/api/sessions/{id}/live")
async def live(websocket: WebSocket, id: str):
    if not valid_origin(websocket.headers.get("origin"), websocket.headers.get("host")):
        await websocket.close(code=1008)
        return
    session = sessions.get(id)
    if not session or session.socket or session.closed:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    session.socket = websocket
    await session.emit({"type": "snapshot", **session.snapshot(), "results": session.results})
    last_status = 0
    try:
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                break
            session.last_seen = time.monotonic()
            if message.get("bytes") is not None:
                raise ValueError("La conexión de resultados no recibe audio")
            if message.get("text"):
                event = json.loads(message["text"])
                if event.get("type") != "ping":
                    raise ValueError("Mensaje no reconocido")
            if time.monotonic() - last_status > .9:
                await session.emit({"type": "status", **session.snapshot()})
                last_status = time.monotonic()
    except (WebSocketDisconnect, RuntimeError):
        pass
    except (ValueError, json.JSONDecodeError):
        await websocket.close(code=1003, reason="Audio o mensaje inválido")
    finally:
        session.socket = None
        session.last_seen = time.monotonic()


class Reference(BaseModel):
    text: str = Field(min_length=1, max_length=150000)


@app.post("/api/sessions/{id}/evaluate")
async def score(id: str, reference: Reference):
    session = get_session(id)
    if session.state != "complete":
        raise HTTPException(409, "Espera a que termine la transcripción para evaluar la sesión completa.")
    try:
        texts = session.snapshot()["models"]
        metrics = await asyncio.to_thread(lambda: {key: evaluate(reference.text, texts[key]["text"]) for key in MODELS})
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    session.reference = reference.text
    session.metrics = metrics
    return metrics


def wav_header(samples):
    size = samples * 2
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", size + 36, b"WAVE", b"fmt ", 16, 1, 1,
                       RATE, RATE * 2, 2, 16, b"data", size)


@app.get("/api/sessions/{id}/audio.wav")
async def audio(id: str, request: Request):
    session = get_session(id)
    if not session.has_audio:
        raise HTTPException(404, "El registro conserva texto y hablantes, no el audio original.")
    if session.state in {"uploading", "decoding"}:
        raise HTTPException(409, "Espera a que termine la extracción del audio.")
    # Byte ranges make timestamp seeking work in Safari as well as Chromium.
    total = 44 + session.samples * 2
    start, end, status_code = 0, total - 1, 200
    requested_range = request.headers.get("range")
    if requested_range:
        try:
            unit, value = requested_range.split("=", 1)
            left, right = value.split("-", 1)
            if unit != "bytes" or "," in value:
                raise ValueError
            if left:
                start = int(left)
                end = min(int(right), total - 1) if right else total - 1
            else:
                suffix = int(right)
                if suffix <= 0:
                    raise ValueError
                start = max(0, total - suffix)
            if start < 0 or start > end or start >= total:
                raise ValueError
            status_code = 206
        except ValueError:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{total}"})
    # Open immediately so explicit session deletion cannot race the stream.
    source = session.path.open("rb")
    def stream():
        try:
            if start < 44:
                yield wav_header(session.samples)[start:min(end+1,44)]
            offset = max(start,44)
            source.seek(max(0, offset-44))
            remaining = end-offset+1
            while remaining > 0:
                data = source.read(min(65536, remaining))
                if not data:
                    break
                remaining -= len(data)
                yield data
        finally:
            source.close()
    headers = {"Content-Length": str(end-start+1), "Accept-Ranges": "bytes",
               "Content-Disposition": 'inline; filename="habla-audio.wav"'}
    if status_code == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{total}"
    return StreamingResponse(stream(), status_code=status_code, media_type="audio/wav", headers=headers)


@app.get("/api/sessions/{id}/export/{format}")
async def export(id: str, format: str):
    session = get_session(id)
    if session.state not in {"complete", "partial"}:
        raise HTTPException(409, "Espera a que termine el procesamiento antes de exportar.")
    snapshot = session.snapshot()
    if format == "json":
        snapshot["analysis"] = session.analysis.snapshot(include_items=True)
        data = json.dumps({**snapshot, "results": session.results, "reference": session.reference}, ensure_ascii=False, indent=2)
        media = "application/json"
    elif format == "findings.csv":
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["tipo_registro", "estado_analisis", "inicio_s", "fin_s", "voz", "rol", "categoria", "criterio", "puntaje_no_calibrado", "revision", "correccion", "contexto", "emocion", "ironia_experimental", "matriz_sha256"])
        analysis = session.analysis.snapshot(include_items=True)
        writer.writerow([safe_csv(v) for v in ["estado", analysis["state"], "", "", "", "",
            "Sin diagnóstico automático; ausencia de hallazgos no descarta riesgo.", "", "", "", "",
            "; ".join(analysis["errors"]), "", "", analysis["configuration"]["matrix_sha256"]]])
        for item in analysis["items"]:
            for candidate in item["candidates"]:
                writer.writerow([safe_csv(v) for v in ["hallazgo", analysis["state"], item["start"], item["end"], item["speaker"] or "unknown", item["role"],
                    candidate["category"], f"{candidate['source']['sheet']}!fila {candidate['source']['row']}", candidate["score"],
                    candidate["review"], candidate["correction"] or "", "; ".join(candidate["context_flags"]),
                    item["emotion"].get("label", "no evaluable"), item["irony"].get("score", "no disponible"),
                    analysis["configuration"]["matrix_sha256"]]])
        data, media = "\ufeff" + output.getvalue(), "text/csv"
    elif format == "txt":
        parts = ["HABLA · Laboratorio de transcripción", f"Estado: {session.state}",
                 "Configuración: " + json.dumps(snapshot["configuration"], ensure_ascii=False)]
        for key, name in snapshot["configuration"]["models"].items():
            parts.extend(["", name, snapshot["models"][key]["text"]])
            if key in session.errors:
                parts.append(session.errors[key])
        data, media = "\n".join(parts), "text/plain"
    elif format == "csv":
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["modelo", "estado", "duracion_audio_s", "procesado_s", "inferencia_s", "rtf", "wer", "cer", "sustituciones", "omisiones", "inserciones", "configuracion"])
        for key, name in snapshot["configuration"]["models"].items():
            state = snapshot["models"][key]
            metric = (session.metrics or {}).get(key, {})
            writer.writerow([name, state["state"], snapshot["duration"], state["processed_seconds"], state["inference_seconds"], state["rtf"],
                             *[metric.get(m, "") for m in ("wer", "cer", "substitutions", "deletions", "insertions")],
                             json.dumps(snapshot["configuration"], ensure_ascii=False)])
        data, media = "\ufeff" + output.getvalue(), "text/csv"
    else:
        raise HTTPException(404, "Formato no disponible")
    return Response(data, media_type=media, headers={"Content-Disposition": f'attachment; filename="habla-resultados.{format}"'})



@app.get("/api/sessions/{id}/benchmark")
async def benchmark(id: str):
    from psycode_lab.contract import normalize
    session = get_session(id)
    raw = {**session.snapshot(), "analysis": session.analysis.snapshot(include_items=True), "results": session.results}
    return normalize(raw)


@app.post("/api/benchmark/normalize")
async def normalize_export(raw: dict):
    from psycode_lab.contract import normalize
    try:
        return normalize(raw)
    except (ValueError, KeyError, TypeError):
        raise HTTPException(422, "Exportación incompatible con el contrato común.") from None


app.mount("/", StaticFiles(directory=ROOT / "static", html=True), name="web")
