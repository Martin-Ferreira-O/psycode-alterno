import subprocess
from threading import Event, Lock
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from psycode_agent.smile_check import SmileCheckWorker


def test_lost_probe_receipt_does_not_repeat_login(monkeypatch):
    config = SimpleNamespace(smile_source="smile", smile_command="", smile_timeout=300)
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
        assert "--salida" not in args and "--boxes" not in args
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


@pytest.mark.parametrize(("source", "command", "result"), [
    ("", "", "missing_profile"),
    ("another-source", "", "source_mismatch"),
    ("smile", "external", "external_command"),
])
def test_check_does_not_contact_smile_without_matching_builtin_profile(monkeypatch, source, command, result):
    config = SimpleNamespace(smile_source=source, smile_command=command)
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
