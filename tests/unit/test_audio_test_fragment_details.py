import json
from pathlib import Path

import httpx
import pytest
from jsonschema import Draft202012Validator

from psycode_agent import audio_test


def details():
    return [
        {"sequence": 0, "start_sample": 0, "end_sample": 480000, "status": "no_signal"},
        {"sequence": 1, "start_sample": 480000, "end_sample": 960000, "status": "signal"},
        {"sequence": 2, "start_sample": 960000, "end_sample": 976000, "status": "indeterminate",
         "reason": "CONTEXT_NOT_EVALUABLE"},
    ]


def state(fragments):
    return {
        "test_id": "synthetic", "box": "box-3", "scenario": "alerta", "samples": 976000,
        "started_at": "2026-11-11T00:00:00Z", "state": "completed", "accepted": 3, "analyzed": 3,
        "indeterminate": 1, "expected": 3, "alerts": [{"severity": 1, "start": 45}],
        "fragment_profile_version": 2, "audio_chunk_duration": 30, "audio_chunk_overlap": 0,
        "fragments": fragments,
    }


def fetch(data):
    with httpx.Client(transport=httpx.MockTransport(
            lambda _: httpx.Response(200, json={"success": True, "data": data}))) as client:
        return audio_test._status(client, "GET", "https://test.invalid/test",
                                  {key: data[key] for key in ("test_id", "box", "scenario", "samples")}, 3)[1]


def test_fragment_details_match_shared_schema_and_show_results_with_video_offset():
    path = Path(__file__).resolve().parents[2] / "contracts" / "audio-test-fragment-details-v1.schema.json"
    fragments = details()
    Draft202012Validator(json.loads(path.read_text())).validate(fragments)
    text = audio_test._report(fetch(state(fragments)), position=284)
    assert "1. 04:44–05:14 · Sin señal detectada" in text
    assert "2. 05:14–05:44 · Señal detectada" in text
    assert "3. 05:44–05:45 · Indeterminado · Contexto insuficiente para evaluar" in text


def test_old_server_summary_still_renders():
    data = state(details())
    del data["fragments"]
    text = audio_test._report(fetch(data))
    assert "Fragmentos analizados: 3/3" in text
    assert "Resultados por fragmento" not in text


@pytest.mark.parametrize("field, value", [
    ("sequence", 0), ("end_sample", 960001), ("status", "analyzing"),
])
def test_inconsistent_fragments_are_rejected(field, value):
    fragments = details()
    fragments[1][field] = value
    with pytest.raises(audio_test.AudioTestError, match="estado de prueba inválido"):
        fetch(state(fragments))
