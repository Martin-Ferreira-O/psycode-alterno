"""Async process bridge and session-local review state; no ML imports in the web app."""
import asyncio
import copy
import json
import os
import sys
import time
from pathlib import Path

from .clinical import THRESHOLDS
from .matrix import load_matrix

ROOT = Path(__file__).resolve().parent.parent
KEYS = ("text", "irony", "emotion", "diarization")


class AnalysisPool:
    def __init__(self, remote=False):
        self.remote = remote
        self.process = None
        self.lock = None
        self.status = {k: {"state": "idle", "message": "Pendiente de preparación"} for k in KEYS}
        self.preparing = False
        if remote:
            for key in ("irony", "emotion"):
                self.status[key] = {"state": "disabled", "message": "Desactivado en la arquitectura API"}
            self.status["diarization"] = {"state": "ready", "message": "Voces por trabajo de Speechmatics; roles sin confirmar"}

    @property
    def available(self):
        if self.remote:
            return self.status["text"]["state"] == "ready" and not self.preparing
        return any(s["state"] == "ready" for s in self.status.values()) and not self.preparing

    async def request(self, command, timeout=300):
        if self.lock is None:
            self.lock = asyncio.Lock()
        async with self.lock:
            if self.process is None or self.process.returncode is not None:
                await self.terminate()
                python = Path(sys.executable) if self.remote else ROOT / ".venv-analysis" / "bin" / "python"
                if not python.is_file():
                    raise RuntimeError("Instala el entorno con scripts/setup-analysis.sh")
                if command["op"] != "prepare":
                    raise RuntimeError("El proceso de análisis se detuvo; prepara los modelos otra vez")
                self.process = await asyncio.create_subprocess_exec(
                    str(python), "-m", "whisper_compare.remote_analysis_worker" if self.remote else "whisper_compare.analysis_worker", cwd=ROOT,
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL, limit=4 * 1024 * 1024,
                    env={**os.environ, "PYTHONUNBUFFERED": "1"})
            try:
                self.process.stdin.write((json.dumps(command, ensure_ascii=False) + "\n").encode())
                await self.process.stdin.drain()
                line = await asyncio.wait_for(self.process.stdout.readline(), timeout)
                if not line:
                    raise RuntimeError("El proceso de análisis se detuvo")
                response = json.loads(line)
            except (asyncio.CancelledError, asyncio.TimeoutError, BrokenPipeError, ConnectionError, ValueError, RuntimeError):
                await self.terminate()
                raise
            if not response["ok"]:
                raise RuntimeError(response["error"])
            return response["result"]

    async def prepare(self):
        try:
            for key in (("text",) if self.remote else KEYS):
                if self.status[key]["state"] == "ready":
                    continue
                self.status[key] = {"state": "loading", "message": "Validando configuración…" if self.remote else "Descargando o cargando…"}
                try:
                    if self.remote:
                        from .providers.settings import Settings
                        Settings.from_env().validate("jev")
                    self.status[key] = await self.request({"op": "prepare", "key": key}, timeout=1800)
                except Exception as exc:
                    detail = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
                    hint = " Acepta las condiciones de Community-1 y configura HF_TOKEN localmente." if key == "diarization" else " Revisa la instalación y vuelve a preparar."
                    self.status[key] = {"state": "error", "message": f"No disponible ({detail}).{hint}"}
        finally:
            self.preparing = False

    async def terminate(self):
        process, self.process = self.process, None
        if process and process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()
        for key in (("text",) if self.remote else KEYS):
            if self.status[key]["state"] == "ready":
                self.status[key] = {"state": "error", "message": "Proceso detenido; vuelve a preparar los modelos."}

    async def reset(self):
        if self.process and self.process.returncode is None:
            await self.request({"op": "reset"}, timeout=15)

    async def close(self):
        await self.terminate()
        self.lock = None


class SessionAnalysis:
    def __init__(self, session, pool, enabled=False):
        self.session = session
        self.pool = pool
        self.enabled = enabled
        self.queue = asyncio.Queue(maxsize=64 if getattr(pool, "remote", False) else 0)
        self.queued_at = {}
        self.usage = {"input_tokens": 0, "output_tokens": 0}
        self.items = []
        self.roles = {}
        self.errors = {}
        self.revision = 0
        self.processed = 0.
        self.seconds = 0.
        self.task = asyncio.create_task(self.run()) if enabled else None
        self.configuration = {"experimental": True, "text_source": "large", "thresholds": THRESHOLDS,
                              "matrix_sha256": load_matrix()["sha256"],
                              "models": copy.deepcopy(pool.status)}
        if getattr(pool, "remote", False):
            from .providers.jev import QUESTIONS_VERSION
            self.configuration.update(provider="jev", questions_version=QUESTIONS_VERSION,
                                      text_source="speechmatics", auxiliary_models="disabled",
                                      gateway=pool.status["text"].get("provider", "typesafe"))

    def enqueue(self, result):
        if self.enabled:
            try:
                self.queue.put_nowait(result)
                self.queued_at[result["id"]] = time.monotonic()
            except asyncio.QueueFull:
                self.errors["queue"] = "Cola de análisis llena; resultado parcial. Revisión manual necesaria."

    def snapshot(self, include_items=False):
        unfinished = self.queue._unfinished_tasks
        if "large" in self.session.errors:
            self.errors["large"] = "Análisis textual incompleto: la transcripción no está disponible."
        if self.enabled:
            for key, model in self.pool.status.items():
                if model["state"] not in {"ready", "disabled"}:
                    self.errors[key] = model["message"]
        state = "disabled" if not self.enabled else "processing" if unfinished else "waiting" if self.session.state in {"uploading", "decoding", "processing"} else "partial" if self.errors or any(key in self.session.errors for key in ("large", "video")) else "complete"
        output = {"state": state, "enabled": self.enabled, "pending_fragments": unfinished,
                  "processed_seconds": self.processed, "inference_seconds": self.seconds,
                  "pending_seconds": max(0., self.session.samples / 16000 - self.processed) if self.enabled else 0,
                  "roles": dict(self.roles), "errors": dict(self.errors), "revision": self.revision,
                  "configuration": self.configuration}
        output["usage"] = dict(self.usage)
        if include_items:
            output["items"] = self.public_items()
        return output

    def public_items(self):
        items = copy.deepcopy(self.items)
        for item in items:
            item["role"] = item.get("role_override") or self.roles.get(item["speaker"], "unknown")
        return items

    async def publish(self):
        self.revision += 1
        await self.session.emit({"type": "analysis", "analysis": self.snapshot()})

    async def run(self):
        while True:
            result = await self.queue.get()
            work_started = time.monotonic()
            try:
                queue_wait = time.monotonic() - self.queued_at.pop(result["id"], time.monotonic())
                response = await self.pool.request({"op": "analyze", "session": self.session.id,
                                                    "path": str(self.session.path), "result": result,
                                                    "matrix_sha256": self.configuration["matrix_sha256"],
                                                    "roles": self.roles}, timeout=600)
                if not self.session.closed:
                    for item in response["items"]:
                        item.setdefault("timings", {}).update(analysis_queue_wait_seconds=queue_wait,
                                                              analysis_seconds=response["inference_seconds"],
                                                              analysis_server_elapsed_seconds=time.monotonic() - self.session.started_at)
                    for key, value in response.get("usage", {}).items():
                        self.usage[key] = self.usage.get(key, 0) + value
                    self.items.extend(response["items"])
                    for speaker in response["speakers"]:
                        self.roles.setdefault(speaker, "unknown")
                    self.errors.update(response["errors"])
                    self.processed = response["processed_seconds"]
                    self.seconds += response["inference_seconds"]
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.seconds += time.monotonic() - work_started
                self.errors["worker"] = f"Análisis parcial ({type(exc).__name__}); la transcripción continúa."
            finally:
                self.queue.task_done()
                if not self.session.closed:
                    await self.publish()

    async def dispose(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            try:
                await self.pool.reset()
            except Exception:
                await self.pool.close()
        self.items.clear()
        self.roles.clear()


def safe_csv(value):
    value = str(value)
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value
