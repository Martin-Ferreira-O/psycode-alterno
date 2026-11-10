"""Regresiones del relay de una instalación Windows sin OBS ni audio real."""

import os
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from psycode_agent import windows_media


LOCAL = {"STREAM_URL": "rtsp://127.0.0.1:8554/sala18", "PSYCODE_AGENT_TOKEN": "synthetic"}


@pytest.fixture
def media_processes(tmp_path, monkeypatch):
    directory = tmp_path / "MediaMTX"
    directory.mkdir()
    for name in ("mediamtx.exe", "mediamtx-local.yml"):
        (directory / name).touch()
    monkeypatch.setattr(windows_media.sys, "frozen", True, raising=False)
    monkeypatch.setattr(windows_media.sys, "executable", str(tmp_path / "PsycodeAgent.exe"))
    monkeypatch.setattr(windows_media, "os", SimpleNamespace(name="nt", environ={
        "SystemRoot": "C:/Windows", "mtx_RTSPADDRESS": ":8554", "RTSP_CONFKEY": "fixture",
        "PSYCODE_AGENT_TOKEN": "synthetic",
    }))
    monkeypatch.setattr(windows_media.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    port_used = Mock(return_value=False)
    job = Mock()
    start = Mock()
    monkeypatch.setattr(windows_media, "_local_port_in_use", port_used)
    monkeypatch.setattr(windows_media, "_ProcessJob", Mock(return_value=job))
    monkeypatch.setattr(windows_media.subprocess, "Popen", start)
    return directory, port_used, job, start


def test_local_media_relay_restarts_after_failure_and_closes_owned_process(media_processes):
    directory, _, job, start = media_processes
    first = Mock(pid=1, **{"poll.side_effect": [None, 1]})
    second = Mock(pid=2)
    start.side_effect = [first, second]
    relay = windows_media.LocalMediaRelay()
    relay.ensure_running(LOCAL)
    assert start.call_args.args == ([str(directory / "mediamtx.exe"), str(directory / "mediamtx-local.yml")],)
    assert start.call_args.kwargs["env"] == {"SystemRoot": "C:/Windows"}
    job.assign.assert_called_once_with(1)

    relay.ensure_running(LOCAL)
    assert start.call_count == 1
    relay.ensure_running(LOCAL)
    assert start.call_count == 2
    assert job.assign.call_args.args == (2,)

    relay.close()
    job.close.assert_called_once_with()
    second.wait.assert_called_once_with(timeout=3)


def test_media_relay_leaves_custom_and_running_sources_in_place(media_processes):
    _, port_used, job, start = media_processes
    relay = windows_media.LocalMediaRelay()
    relay.ensure_running({"STREAM_URL": "rtsp://external.example.test:8554/sala18"})
    relay.ensure_running({"STREAM_URL": "rtsp://127.0.0.1:8554/custom"})
    port_used.assert_not_called()
    port_used.return_value = True
    relay.ensure_running(LOCAL)
    port_used.assert_called_once_with()
    start.assert_not_called()
    relay.close()
    job.close.assert_not_called()


@pytest.mark.skipif(os.name != "nt", reason="Los Job Objects son una API de Windows")
def test_windows_job_closes_a_synthetic_child():
    job = windows_media._ProcessJob()
    # Usar el intérprete base evita asociar solo el lanzador del venv.
    with subprocess.Popen([sys._base_executable, "-c", "import time; time.sleep(30)"]) as child:
        try:
            job.assign(child.pid)
            assert child.poll() is None
            job.close()
            child.wait(timeout=3)  # El cierre del Job puede devolver código cero.
        finally:
            job.close()
            if child.poll() is None:
                child.terminate()
