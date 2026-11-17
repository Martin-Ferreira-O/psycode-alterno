import subprocess
from threading import Event, Lock
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from psycode_agent.smile_check import SmileCheckWorker
from psycode_agent.smile_profile import SmileProfile


def test_lost_probe_receipt_does_not_repeat_login(monkeypatch, tmp_path):
    config = SimpleNamespace()
    profile = SmileProfile(1, "smile", "https://smile.example.test/index.php/", 300, 300, 30, "smile.json.v1", "America/Santiago")
    monkeypatch.setattr("psycode_agent.smile.load_credentials", lambda config, profile: ("profile-user", "profile-password"))
    monkeypatch.setenv("PSYCODE_ENV_FILE", str(tmp_path / "agent.dpapi"))
    monkeypatch.setattr("psycode_agent.smile_check.fetch_profile", lambda _: profile)
    worker = SmileCheckWorker(config, Event())
    task = {"request_id": str(uuid4()), "source": "smile"}
    requests, downloads = [], []

    def request(data):
        requests.append(data)
        if len(requests) == 1:
            return task
        if len(requests) == 2:
            raise httpx.ReadTimeout("synthetic")

    def run(args, **kwargs):
        downloads.append(args)
        assert args[1:3] == ["-m", "psycode_agent.smile_scraper"]
        assert args[-1] == "--catalogo"
        assert "--salida" not in args and "--boxes" not in args and "--env-file" not in args
        assert "--sin-tls" not in args
        assert kwargs["env"]["SMILE_USER"] == "profile-user"
        assert kwargs["env"]["SMILE_PASSWORD"] == "profile-password"
        assert kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL
        assert kwargs["timeout"] == 60

    monkeypatch.setattr(worker, "_request", request)
    monkeypatch.setattr("psycode_agent.smile_check.subprocess.run", run)
    with pytest.raises(httpx.ReadTimeout):
        worker.step()
    worker.step()
    assert len(downloads) == 1
    assert requests[1] == requests[2] == {
        "action": "finish", "request_id": task["request_id"], "result": "ok",
    }


@pytest.mark.parametrize(("source", "result"), [
    ("", "missing_profile"),
    ("another-source", "source_mismatch"),
])
def test_check_does_not_contact_smile_without_matching_builtin_profile(monkeypatch, source, result):
    config = SimpleNamespace()
    monkeypatch.setattr("psycode_agent.smile_check.fetch_profile", lambda _: SimpleNamespace(source=source) if source else None)
    collector = SimpleNamespace(check_lock=Lock())
    worker = SmileCheckWorker(config, Event(), collector)
    requests = []

    def request(data):
        requests.append(data)
        return {"request_id": str(uuid4()), "source": "smile"}

    monkeypatch.setattr(worker, "_request", request)
    monkeypatch.setattr("psycode_agent.smile_check.subprocess.run", lambda *args, **kw: pytest.fail("Smile consultado"))
    with collector.check_lock:
        worker.step()
    assert not requests  # Espera si hay una recolección normal en curso.
    worker.step()
    assert requests[-1]["result"] == result


def test_check_completes_claim_when_remote_profile_is_invalid(monkeypatch):
    def invalid_profile(_):
        raise ValueError("INVALID_SMILE_PROFILE")

    monkeypatch.setattr("psycode_agent.smile_check.fetch_profile", invalid_profile)
    worker = SmileCheckWorker(SimpleNamespace(), Event())
    request_id = str(uuid4())
    requests = []

    def request(data):
        requests.append(data)
        if data["action"] == "claim":
            return {"request_id": request_id, "source": "smile"}

    monkeypatch.setattr(worker, "_request", request)
    worker.step()
    assert requests[-1] == {"action": "finish", "request_id": request_id, "result": "failed"}
