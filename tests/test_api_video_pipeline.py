"""Uploaded synthetic video through real adapters, with HTTP replaced by a double."""
import asyncio
import json
import httpx
import pytest
from test_video_upload import backend, create, synthetic_video, wait_finished
from test_remote_providers import settings, entry, jev_response
from whisper_compare.providers.speechmatics import SpeechmaticsTranscriptor
from whisper_compare.providers.jev import JevAnalizador


@pytest.mark.parametrize("gateway", ["typesafe", "openrouter"])
def test_video_to_common_risk_output_without_external_requests(backend, gateway):
    client, pool, analysis, tmp_path = backend
    config = settings(jev_provider=gateway, openrouter_key="synthetic-router-key")
    calls = []

    def handler(request):
        calls.append((request.method, request.url.host))
        if request.url.host in {"api.typesafe.ai", "openrouter.ai"}:
            assert request.url.host == ("openrouter.ai" if gateway == "openrouter" else "api.typesafe.ai")
            response = jev_response()
            response["model"] = config.analysis_model
            return httpx.Response(200, json=response)
        if request.method == "POST": return httpx.Response(201, json={"id": "synthetic-job"})
        if request.method == "DELETE": return httpx.Response(200, json={})
        if request.url.path.endswith("transcript"):
            return httpx.Response(200, json={"results": [entry("He pensado en suicidarme", .1, .8)]})
        return httpx.Response(200, json={"job": {"status": "done"}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as providers:
        transcriber = SpeechmaticsTranscriptor(config, providers)
        classifier = JevAnalizador(config, providers)
        pool.settings = config
        pool.transcribe = lambda key, path, chunk: transcriber.transcribe(path, chunk)
        analysis.status = {**analysis.status, "text": {"state": "ready", "provider": gateway}}

        async def analyze(job, timeout=0):
            return await asyncio.to_thread(classifier.analyze, job)

        analysis.request = analyze
        data = synthetic_video(tmp_path / "synthetic.mkv", seconds=3)
        identifier = create(client, data)
        assert client.put(f"/api/sessions/{identifier}/video", content=data,
                          headers={"content-type": "application/octet-stream"}).status_code == 202
        wait_finished(client, identifier)
        response = client.get(f"/api/sessions/{identifier}/benchmark")
        report = response.json()
        assert report["proposal"] == "api" and report["state"] == "complete"
        assert report["result"] == "riesgo_detectado"
        signal = report["signals"][0]
        assert signal["level"] == 1 and signal["original_level"] == 2
        assert signal["risk_type"] == "ideacion_suicida"
        assert signal["transcription_fragment"] == "He pensado en suicidarme"
        assert report["configuration"]["transcription"]["jev_provider"] == gateway
        assert "synthetic-router-key" not in response.text and "synthetic-sm-key" not in response.text
        assert any(method == "DELETE" for method, host in calls)
