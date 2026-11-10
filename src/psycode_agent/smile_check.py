"""Prueba solicitada por Gestión de PCs; no descarga ni publica agendas."""

import os
import re
import subprocess
import sys
from pathlib import Path
from uuid import UUID

import httpx

CAPABILITY = "agenda.smile-check.v1"
ENDPOINT = "/api/v1/internal/smile-collector-check"


class SmileCheckWorker:
    def __init__(self, config, stop, collector=None):
        self.config = config
        self.stop = stop
        self.collector = collector
        self.result = None

    def _request(self, data):
        response = httpx.post(
            self.config.backend_url + ENDPOINT, json=data,
            headers={"Authorization": "Agent " + self.config.agent_token},
            timeout=min(10, self.config.http_timeout),
        )
        if response.status_code in {403, 409} and data["action"] == "finish":
            return None  # Solicitud vencida, sustituida o sin alcance vigente.
        response.raise_for_status()
        result = response.json()["data"]
        if data["action"] == "finish" and (
                not isinstance(result, dict) or set(result) != {"recorded"} or result["recorded"] is not True):
            raise ValueError("SMILE_CHECK_INVALID_RECEIPT")
        return result

    def _check(self, source):
        if not self.config.smile_source:
            return "missing_profile"
        if self.config.smile_source != source:
            return "source_mismatch"
        if self.config.smile_command:
            return "external_command"
        try:
            subprocess.run(
                [sys.executable, "-m", "psycode_agent.smile_scraper", "--env-file",
                 str(Path(os.getenv("PSYCODE_ENV_FILE", ".env")).resolve()), "--catalogo"],
                timeout=min(60, self.config.smile_timeout), check=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except subprocess.TimeoutExpired:
            return "timeout"
        except (OSError, subprocess.CalledProcessError):
            return "failed"
        return "ok"

    def step(self):
        if self.result is not None:
            self._request(self.result)
            self.result = None
        # El login de prueba no debe intercalarse con una recolección en curso.
        lock = self.collector.check_lock if self.collector else None
        if lock is not None and not lock.acquire(blocking=False):
            return
        try:
            task = self._request({"action": "claim"})
            if task is None or self.stop.is_set():
                return
            if (not isinstance(task, dict) or set(task) != {"request_id", "source"}
                    or not isinstance(task["source"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", task["source"])
                    or not isinstance(task["request_id"], str)
                    or str(UUID(task["request_id"])) != task["request_id"]):
                return
            self.result = {"action": "finish", "request_id": task["request_id"],
                           "result": self._check(task["source"])}
        finally:
            if lock is not None:
                lock.release()
        self._request(self.result)
        self.result = None

    def run(self):
        while not self.stop.is_set():
            try:
                self.step()
            except (httpx.HTTPError, OSError, ValueError, KeyError, TypeError):
                pass  # Nunca escribir respuestas, configuración ni datos de Smile.
            self.stop.wait(10)
