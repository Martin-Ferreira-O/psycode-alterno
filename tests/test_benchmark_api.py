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


@pytest.mark.parametrize("failure", [None, "transcription", "analysis", "video"])
def test_minimum_output_contract_including_failures(backend, failure, monkeypatch):
    import time
    import jsonschema
    client, pool, analysis, tmp_path = backend
    if failure == "transcription":
        pool.fail = True
    if failure == "analysis":
        async def failed_request(*args, **kwargs):
            raise RuntimeError("private provider detail")
        monkeypatch.setattr(analysis, "request", failed_request)
    data = b"invalid video" if failure == "video" else synthetic_video(tmp_path / "case.mkv", seconds=1)
    response = client.post("/api/sessions", json={"case_id": "CASE-API-001", "source": "video", "analysis_enabled": True, "video_suffix": ".mkv", "video_size": len(data)})
    assert response.status_code == 201
    identifier = response.json()["id"]
    client.put(f"/api/sessions/{identifier}/video", content=data, headers={"content-type": "application/octet-stream"})
    wait_finished(client, identifier)
    report = client.get(f"/api/sessions/{identifier}/benchmark").json()
    schema = json.loads((Path(__file__).resolve().parents[1] / "schemas/output.schema.json").read_text())
    jsonschema.validate(report, schema)
    assert report["case_id"] == "CASE-API-001"
    assert report["proposal"] == "api"
    assert report["timings"]["total_elapsed_seconds"] > 0
    exported = client.get(f"/api/sessions/{identifier}/export/json").json()
    assert normalize(exported) == report
    time.sleep(.02)
    assert client.get(f"/api/sessions/{identifier}/benchmark").json() == report
    if failure:
        assert report["state"] == "partial" and report["result"] == "indeterminado"
        assert report["errors"] and "private" not in str(report)
        if failure != "video":
            assert report["timings"]["processing_seconds"] > 0
    else:
        assert report["result"] == "sin_riesgo_detectado" and not report["errors"]
        assert report["signals"][0]["transcription_fragment"] == "Muestra sintética."


@pytest.mark.parametrize("case_id", ["", " ", " leading", "trailing ", "x" * 129])
def test_invalid_case_id_is_rejected(backend, case_id):
    client, *_ = backend
    response = client.post("/api/sessions", json={"case_id": case_id, "video_suffix": ".mkv", "video_size": 1})
    assert response.status_code == 422


@pytest.mark.parametrize("original,level", [(1, 1), (3, 2), (7, 3)])
def test_api_risk_output_has_type_level_and_original_fragment(backend, monkeypatch, original, level):
    client, pool, analysis, tmp_path = backend
    request = analysis.request
    async def flagged_request(*args, **kwargs):
        response = await request(*args, **kwargs)
        response["items"][0]["candidates"] = [{"matrix_level": original, "category": "Sintético"}]
        return response
    monkeypatch.setattr(analysis, "request", flagged_request)
    data = synthetic_video(tmp_path / "risk.mkv", seconds=1)
    identifier = create(client, data)
    client.put(f"/api/sessions/{identifier}/video", content=data, headers={"content-type": "application/octet-stream"})
    wait_finished(client, identifier)
    report = client.get(f"/api/sessions/{identifier}/benchmark").json()
    assert report["case_id"] == f"case-{identifier}"
    assert report["state"] == "complete" and report["result"] == "riesgo_detectado"
    signal = report["signals"][0]
    assert signal["risk_type"] and signal["level"] == level
    assert signal["transcription_fragment"] == "Muestra sintética."
    assert signal["original_level"] == original
