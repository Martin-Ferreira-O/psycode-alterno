import hashlib
import json
from pathlib import Path
import pytest
from test_video_upload import backend, create, synthetic_video, wait_finished
from psycode_lab.contract import normalize


def test_common_export_matches_uploaded_video_and_cli_contract(backend):
    client, pool, analysis, tmp_path = backend
    data = synthetic_video(tmp_path / "synthetic.mkv", seconds=3)
    identifier = create(client, data)
    assert client.put(f"/api/sessions/{identifier}/video", content=data, headers={"content-type": "application/octet-stream"}).status_code == 202
    wait_finished(client, identifier)
    report = client.get(f"/api/sessions/{identifier}/benchmark").json()
    assert report["state"] == "complete"
    assert report["input"]["sha256"] == hashlib.sha256(data).hexdigest()
    assert report["result"] == "sin_riesgo_detectado"
    assert report["timings"]["total_elapsed_seconds"] >= 0
    raw = client.get(f"/api/sessions/{identifier}/export/json").json()
    assert report == normalize(raw)
    # Browser can normalize a retained job even after server session is discarded.
    assert client.delete(f"/api/sessions/{identifier}").status_code == 200
    response = client.post("/api/benchmark/normalize", json=raw)
    assert response.status_code == 200 and response.json() == report


def test_microphone_input_and_binary_socket_are_rejected(backend):
    client, pool, analysis, tmp_path = backend
    assert client.post("/api/sessions", json={"source": "microphone"}).status_code == 422
    assert client.post("/api/sessions", json={}).status_code == 422
    assert client.post("/api/sessions").status_code == 422
    assert client.post("/api/sessions/x/stop").status_code == 405


def test_malformed_export_is_visible_validation_error(backend):
    client, pool, analysis, tmp_path = backend
    response = client.post("/api/benchmark/normalize", json={"duration": -1})
    assert response.status_code == 422


def test_interface_contains_video_upload_and_comparable_export_only():
    root = Path(__file__).resolve().parents[1]
    js = (root / "static/app.js").read_text()
    html = (root / "static/index.html").read_text()
    assert 'data-format="comparable"' in html
    assert "/benchmark/normalize" in js
    assert "getUserMedia" not in js and "AudioWorklet" not in js
    assert not (root / "static/audio-worklet.js").exists()
