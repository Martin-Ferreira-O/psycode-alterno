"""Synthetic payloads and HTTP doubles only; no API credits or real audio."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

import whisper_compare.app as service
from whisper_compare.analysis import AnalysisPool
from whisper_compare.engine import Chunk, RATE
from whisper_compare.matrix import load_matrix
from whisper_compare.providers.http import ProviderError, SubmissionUncertain, request
from whisper_compare.providers.jev import (CONTEXT_CHOICES, JevAnalizador, questions,
                                         redact, validate_response)
from whisper_compare.providers.settings import Settings
from whisper_compare.providers.speechmatics import (SpeechmaticsPool, SpeechmaticsTranscriptor,
                                                   parse_transcript)
from whisper_compare.providers.cleanup import cleanup_record
from whisper_compare.clinical import jev_candidates


def settings(**kwargs):
    return Settings(speechmatics_key="synthetic-sm-key", jev_key="synthetic-jev-key",
                    external_enabled=True, **kwargs)


def entry(text, start, end, speaker="S1", kind="word", **kwargs):
    return {"type": kind, "start_time": start, "end_time": end,
            "alternatives": [{"content": text, "speaker": speaker, "confidence": .9}], **kwargs}


def jev_response():
    return {"model": "jev-1.13.0", "answers": {
        "context": {"type": "choice", "choice": "afirmacion_propia", "confidence": .9,
                    "probabilities": {k: float(k == "afirmacion_propia") for k in CONTEXT_CHOICES}},
        **{f"signal_{i}": {"type": "noul", "noul": .9 if i == 2 else .01} for i in range(8)}},
        "usage": {"input_tokens": 200, "output_tokens": 30}}


def job(session="session-a", sequence=0, text="He pensado en suicidarme", end=1.):
    return {"session": session, "matrix_sha256": load_matrix()["sha256"], "roles": {},
            "result": {"id": sequence, "start": end - 1., "end": end,
                       "text": text, "words": [{"text": " " + text, "start": end - 1.,
                                                "end": end, "speaker": f"batch-{sequence}-S1"}]}}


def test_word_ownership_punctuation_repetitions_and_job_local_speakers():
    data = {"results": [entry("contexto", 0., 1.), entry("sí", 2.1, 2.3),
                        entry("sí", 2.4, 2.6), entry(".", 2.6, 2.6, kind="punctuation", attaches_to="previous")]}
    words = parse_transcript(data, Chunk(1, 30*RATE, 60*RATE, 28*RATE), "job")
    assert "".join(w["text"] for w in words).strip() == "sí sí."
    assert words[0]["start"] == 30.1
    assert all(w["speaker"] == "batch-1-S1" for w in words)
    words2 = parse_transcript({"results": [entry("Hola", 0., .3)]}, Chunk(2, 0, RATE, 0), "job2")
    assert words2[0]["speaker"] != words[0]["speaker"]
    assert parse_transcript({"results": [entry("Hola", 0, .2, speaker="UU")]}, Chunk(0, 0, RATE, 0), "j")[0]["speaker"] is None


def test_batch_upload_poll_retrieve_and_delete(tmp_path):
    audio = tmp_path / "audio.pcm"
    audio.write_bytes(b"\0\0" * RATE)
    calls = []
    def handler(req):
        calls.append(req)
        if req.method == "POST":
            body = req.read()
            assert b'"language": "es"' in body and b'"model": "standard"' in body
            assert b'"diarization": "speaker"' in body
            assert b'filename="fragment.wav"' in body
            assert b"RIFF" in body and b"synthetic-sm-key" not in body
            return httpx.Response(201, json={"id": "batch-id"})
        if req.method == "DELETE":
            return httpx.Response(200, json={})
        if req.url.path.endswith("transcript"):
            # The REST API rejects format=json with 422. The SDK's JSON enum
            # denotes the wire format json-v2, not a literal query value json.
            assert dict(req.url.params) == {"format": "json-v2", "wait": "0"}
            return httpx.Response(200, json={"results": [entry("Hola", .1, .4), entry(".", .4, .4, kind="punctuation")]})
        return httpx.Response(200, json={"job": {"status": "done"}})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = SpeechmaticsTranscriptor(settings(region="au1", model="standard"), client).transcribe(audio, Chunk(0, 0, RATE, 0))
    assert result["text"] == "Hola."
    assert result["provider_cleanup"] == "deleted"
    assert result["submitted_audio_seconds"] == 1
    assert all(req.url.host == "au1.asr.api.speechmatics.com" for req in calls)
    assert [r.method for r in calls] == ["POST", "GET", "GET", "DELETE"]
    assert json.loads((tmp_path / "speechmatics-0.json").read_text())["state"] == "deleted"
    assert not any(p.suffix == ".wav" for p in tmp_path.iterdir())


@pytest.mark.parametrize("failed_stage", ["submit", "status", "transcript"])
def test_batch_422_identifies_stage_without_leaking_or_resubmitting(tmp_path, failed_stage):
    audio = tmp_path / "audio.pcm"
    audio.write_bytes(b"\0\0" * RATE)
    calls = []
    labels = {"submit": "creación del trabajo", "status": "consulta del estado",
              "transcript": "descarga de la transcripción"}
    def handler(req):
        calls.append(req.method)
        stage = "submit" if req.method == "POST" else "transcript" if req.url.path.endswith("transcript") else "status"
        if req.method != "DELETE" and stage == failed_stage:
            return httpx.Response(422, json={"detail": "synthetic-private-provider-body"})
        if req.method == "POST":
            return httpx.Response(201, json={"id": "synthetic-job"})
        return httpx.Response(200, json={"job": {"status": "done"}})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ProviderError) as caught:
            SpeechmaticsTranscriptor(settings(), client).transcribe(audio, Chunk(0, 0, RATE, 0))
    assert labels[failed_stage] in str(caught.value) and "HTTP 422" in str(caught.value)
    assert "synthetic-private" not in str(caught.value) and "synthetic-sm-key" not in str(caught.value)
    assert calls.count("POST") == 1
    record = json.loads((tmp_path / "speechmatics-0.json").read_text())
    assert record["state"] == ("new" if failed_stage == "submit" else "deleted")
    if failed_stage != "submit":
        assert calls[-1] == "DELETE"


@pytest.mark.parametrize("failure", ["disconnect", "invalid_json", "server_error", "invalid_id"])
def test_uncertain_submission_is_not_repeated(tmp_path, failure):
    audio = tmp_path / "audio.pcm"
    audio.write_bytes(b"\0\0" * RATE)
    calls = []
    def handler(req):
        calls.append(req)
        if failure == "disconnect":
            raise httpx.ReadTimeout("synthetic-secret-payload")
        if failure == "invalid_json":
            return httpx.Response(201, text="invalid")
        if failure == "invalid_id":
            return httpx.Response(201, json={"id": "../unsafe"})
        return httpx.Response(503, text="synthetic-secret-payload")
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        adapter = SpeechmaticsTranscriptor(settings(), client)
        for _ in range(2):
            with pytest.raises(SubmissionUncertain) as caught:
                adapter.transcribe(audio, Chunk(0, 0, RATE, 0))
            assert "synthetic-secret-payload" not in str(caught.value)
    assert len(calls) == 1
    assert json.loads((tmp_path / "speechmatics-0.json").read_text())["state"] == "uncertain"


def test_rejected_batch_still_deletes_audio(tmp_path):
    audio = tmp_path / "audio.pcm"
    audio.write_bytes(b"\0\0" * RATE)
    calls = []
    def handler(req):
        calls.append(req.method)
        return httpx.Response(201, json={"id": "j"}) if req.method == "POST" else httpx.Response(200, json={"job": {"status": "rejected", "errors": "sensitive"}})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ProviderError, match="rechazó"):
            SpeechmaticsTranscriptor(settings(), client).transcribe(audio, Chunk(0, 0, RATE, 0))
    assert calls == ["POST", "GET", "DELETE"]


def test_delete_failure_keeps_job_correlation(tmp_path):
    audio = tmp_path / "audio.pcm"
    audio.write_bytes(b"\0\0" * RATE)
    def handler(req):
        if req.method == "POST": return httpx.Response(201, json={"id": "j"})
        if req.method == "DELETE": return httpx.Response(401, text="secret")
        if req.url.path.endswith("transcript"): return httpx.Response(200, json={"results": []})
        return httpx.Response(200, json={"job": {"status": "done"}})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = SpeechmaticsTranscriptor(settings(), client).transcribe(audio, Chunk(0, 0, RATE, 0))
    assert result["provider_cleanup"] == "delete_pending"
    assert json.loads((tmp_path / "speechmatics-0.json").read_text())["job_id"] == "j"


@pytest.mark.parametrize("code", [429, 529])
def test_rate_limit_and_overload_retry_bounded(code):
    calls, waits = [], []
    def handler(req):
        calls.append(req)
        return httpx.Response(code, headers={"retry-after": "0.1"}) if len(calls) < 3 else httpx.Response(200, json={})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert request(client, "POST", "https://api.typesafe.ai/v1/systemone", sleep=waits.append).status_code == 200
    assert len(calls) == 3 and waits == [.1, .1]


@pytest.mark.parametrize("code", [401, 403, 422])
def test_permanent_errors_do_not_retry_or_leak_bodies(code):
    calls = []
    def handler(req):
        calls.append(req)
        return httpx.Response(code, text="synthetic-sensitive-body")
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ProviderError) as caught:
            request(client, "GET", "https://example.org")
    assert len(calls) == 1 and "sensitive" not in str(caught.value)


def test_disabled_configuration_never_submits(tmp_path):
    adapter = SpeechmaticsTranscriptor(Settings(), object())
    with pytest.raises(ProviderError, match="deshabilitado"):
        adapter.transcribe(tmp_path / "nonexistent", Chunk(0, 0, RATE, 0))
    assert "synthetic-sm-key" not in repr(settings())
    assert "synthetic-sm-key" not in json.dumps(settings().public())


def test_jev_contract_redaction_and_reviewable_output():
    requests = []
    def handler(req):
        requests.append(json.loads(req.content))
        return httpx.Response(200, json=jev_response())
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        analyzer = JevAnalizador(settings(redact_terms=("Persona Sintética", "Dirección Sintética")), client)
        output = analyzer.analyze(job(text="Persona Sintética, 12.345.678-9, +56 9 1234 5678, test@example.org: He pensado en suicidarme"))
    serialized = json.dumps(requests)
    for text in ("Persona Sintética", "12.345.678-9", "1234 5678", "test@example.org", "session-a", "audio.pcm"):
        assert text not in serialized
    assert requests[0]["model"] == "jev-1.13.0"
    assert requests[0]["questions"] == questions()
    assert output["usage"]["input_tokens"] == 200
    item = output["items"][0]
    assert item["text_state"] == "evaluated"
    assert item["candidates"][0]["matrix_level"] == 2
    assert item["candidates"][0]["score_kind"].startswith("JEV Noul")
    assert item["emotion"]["state"] == item["irony"]["state"] == "disabled"


@pytest.mark.parametrize("mutation", ["missing", "nan", "boolean", "type", "model", "usage", "distribution"])
def test_jev_invalid_answers_are_unavailability(mutation):
    data = jev_response()
    if mutation == "missing": del data["answers"]["signal_2"]
    if mutation == "nan": data["answers"]["signal_2"]["noul"] = float("nan")
    if mutation == "boolean": data["answers"]["signal_2"]["noul"] = True
    if mutation == "type": data["answers"]["signal_2"]["type"] = "score"
    if mutation == "model": data["model"] = "jev-latest"
    if mutation == "usage": data["usage"]["input_tokens"] = -1
    if mutation == "distribution": data["answers"]["context"]["probabilities"]["incierto"] = .5
    with pytest.raises(ProviderError): validate_response(data, "jev-1.13.0")


def test_five_session_contexts_are_isolated_bounded_and_ordered():
    requests = []
    def handler(req):
        requests.append(json.loads(req.content)["state"])
        return httpx.Response(200, json=jev_response())
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        analyzer = JevAnalizador(settings(), client)
        for i in range(5): analyzer.analyze(job(f"s{i}", text=f"texto sintético exclusivo {i}"))
        for i in range(5): analyzer.analyze(job(f"s{i}", 1, text="otro texto", end=2.))
        for i, state in enumerate(requests[5:]):
            assert state["history"][0]["text"] == f"texto sintético exclusivo {i}"
        with pytest.raises(ProviderError, match="duplicado"): analyzer.analyze(job("s0", 1))
        with pytest.raises(ProviderError, match="fuera de orden"): analyzer.analyze(job("s0", 3))
        analyzer.analyze(job("s0", 2, end=100.))
        assert requests[-1]["history"] == []
        analyzer.reset()
        assert analyzer.histories == {} and analyzer.sequences == {}


def test_jev_failure_remains_visible_and_does_not_report_empty_success():
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(401, text="secret"))) as client:
        output = JevAnalizador(settings(), client).analyze(job())
    assert output["errors"]["text"] == "Proveedor respondió HTTP 401"
    assert output["items"][0]["text_state"] == "unavailable"


def test_real_remote_process_preparation_and_empty_analysis_without_network(monkeypatch):
    monkeypatch.setenv("HABLA_EXTERNAL_PROCESSING_ENABLED", "1")
    monkeypatch.setenv("TYPESAFE_API_KEY", "synthetic-jev-key")
    async def run():
        pool = AnalysisPool(remote=True)
        await pool.prepare()
        assert pool.available
        empty = job()
        empty["result"].update(words=[], text="")
        output = await pool.request({"op": "analyze", **empty})
        assert output["items"] == [] and output["usage"]["input_tokens"] == 0
        await pool.reset()
        await pool.close()
    asyncio.run(run())


def test_real_transcription_executor_is_picklable_and_checks_configuration(tmp_path):
    pool = SpeechmaticsPool(Settings())
    pool.load("large")
    assert pool.status["large"]["state"] == "error"
    try:
        future = pool.executors["large"].submit(pool.transcribe, "large", tmp_path / "absent", Chunk(0, 0, RATE, 0))
        with pytest.raises(ProviderError, match="deshabilitado"): future.result(timeout=10)
    finally:
        pool.close()


def test_uncertain_job_is_reconciled_and_deleted_without_upload(tmp_path):
    path = tmp_path / "journal.json"
    path.write_text(json.dumps({"session": "synthetic-session", "sequence": 0,
                               "region": "eu1", "state": "uncertain", "job_id": None}))
    calls = []
    def handler(req):
        calls.append(req.method)
        return httpx.Response(200, json={"jobs": [{"id": "recovered", "config": {
            "tracking": {"reference": "synthetic-session:0"}}}]})
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert cleanup_record(path, settings(), client)
    assert calls == ["GET", "DELETE"]
    assert json.loads(path.read_text())["state"] == "deleted"


def test_no_list_match_does_not_prove_submission_failed(tmp_path):
    path = tmp_path / "journal.json"
    path.write_text(json.dumps({"session": "synthetic-session", "sequence": 0,
                               "region": "eu1", "state": "uncertain", "job_id": None}))
    with httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"jobs": []}))) as client:
        assert not cleanup_record(path, settings(), client)
    assert json.loads(path.read_text())["state"] == "uncertain"




def test_server_restart_preserves_pending_deletion_metadata(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "RUNTIME", tmp_path)
    directory = tmp_path / ("a" * 32)
    directory.mkdir()
    (directory / "audio.pcm").write_bytes(b"synthetic-audio")
    (directory / "speechmatics-0.json").write_text(json.dumps({"state": "delete_pending", "job_id": "j"}))
    # Exercise startup cleanup without touching either provider.
    class Pool:
        def close(self): pass
    class Analysis:
        async def close(self): pass
    monkeypatch.setattr(service, "POOL", Pool())
    monkeypatch.setattr(service, "ANALYSIS", Analysis())
    with TestClient(service.app, base_url="http://localhost"):
        assert not directory.exists()
        assert len(list((tmp_path / "provider-jobs").glob("*.json"))) == 1


def test_batch_timeout_is_bounded_and_requests_forced_deletion(tmp_path, monkeypatch):
    import whisper_compare.providers.speechmatics as speechmatics
    now = [0.]
    monkeypatch.setattr(speechmatics.time, "monotonic", lambda: now[0])
    audio = tmp_path / "audio.pcm"
    audio.write_bytes(b"\0\0" * RATE)
    calls = []
    def handler(req):
        calls.append(req)
        if req.method == "POST": return httpx.Response(201, json={"id": "j"})
        return httpx.Response(200, json={"job": {"status": "running"}})
    def sleep(delay): now[0] += delay
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ProviderError, match="plazo"):
            SpeechmaticsTranscriptor(settings(timeout=1, poll_interval=.3), client, sleep).transcribe(audio, Chunk(0, 0, RATE, 0))
    assert len(calls) < 8 and calls[-1].method == "DELETE"
    assert calls[-1].url.params["force"] == "true"


def test_jev_does_not_invent_nli_scores_or_specific_dimensions():
    found = jev_candidates("He pensado en suicidarme", [.99] * 8, load_matrix())
    assert not any(c["matrix_level"] >= 3 for c in found)
    assert all(c["score_kind"].startswith("JEV") for c in found)
    assert not jev_candidates("No he pensado en suicidarme", [.99] * 8, load_matrix())


def test_jev_context_character_cap_is_enforced():
    sizes = []
    def handler(req):
        state = json.loads(req.content)["state"]
        sizes.append(len(state["current"]["text"]) + sum(len(h["text"]) for h in state["history"]))
        return httpx.Response(200, json=jev_response())
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        analyzer = JevAnalizador(settings(), client)
        for sequence in range(20):
            analyzer.analyze(job(sequence=sequence, text="texto sintético " * 200, end=sequence+1.))
    assert max(sizes) <= 12000
