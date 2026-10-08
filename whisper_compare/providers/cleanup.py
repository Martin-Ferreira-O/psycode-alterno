"""Recover and delete only Batch jobs correlated with local technical journals.

Run explicitly with python -m whisper_compare.providers.cleanup after loading
the same server environment. This command never uploads audio.
"""
import json
import os
from pathlib import Path
import re
import time

import httpx

from .http import ProviderError, json_body, request
from .settings import Settings
from .speechmatics import save_job


def cleanup_record(path, settings, client):
    record = json.loads(path.read_text())
    region = record["region"]
    if region not in {"eu1", "us1", "au1"}:
        raise ProviderError("Región del registro inválida")
    if record["state"] == "deleted":
        return True
    base = f"https://{region}.asr.api.speechmatics.com/v2"
    deadline = time.monotonic() + settings.timeout
    job_id = record.get("job_id")
    if not job_id:
        reference = f"{record['session']}:{record['sequence']}"
        data = json_body(request(client, "GET", base + "/jobs/", deadline=deadline))
        matches = [j for j in data.get("jobs", [])
                   if (j.get("config", {}).get("tracking") or j.get("tracking") or {}).get("reference") == reference]
        # The listing covers recent jobs. No match is not proof of non-acceptance.
        if len(matches) != 1:
            return False
        job_id = matches[0]["id"]
        record["job_id"] = job_id
        save_job(path, record)
    if not isinstance(job_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", job_id):
        raise ProviderError("Identificador de trabajo inválido")
    request(client, "DELETE", f"{base}/jobs/{job_id}", params={"force": "true"}, deadline=deadline)
    record["state"] = "deleted"
    save_job(path, record)
    return True


def main():
    try:
        settings = Settings.from_env()
        settings.validate("speechmatics")
        root = Path(__file__).resolve().parents[2]
        runtime = Path(os.environ.get("HABLA_RUNTIME_DIR", str(root / ".runtime")))
        paths = list(runtime.glob("*/speechmatics-*.json")) + list(runtime.glob("provider-jobs/*-speechmatics-*.json"))
        deleted = pending = 0
        with httpx.Client(timeout=30, headers={"Authorization": f"Bearer {settings.speechmatics_key}"}, trust_env=False) as client:
            for path in paths:
                try:
                    if cleanup_record(path, settings, client):
                        deleted += 1
                    else:
                        pending += 1
                except (ProviderError, ValueError, KeyError, TypeError):
                    pending += 1
        print(f"Registros con borrado confirmado: {deleted}. Pendientes de revisión: {pending}.")
        return int(pending > 0)
    except (ProviderError, ValueError):
        print("No se pudo iniciar el borrado. Revisa la configuración del servidor.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
