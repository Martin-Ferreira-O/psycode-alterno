import copy
import json
from pathlib import Path
import pytest
from psycode_lab.contract import normalize, compare


def raw():
    return {"state": "complete", "source": "video", "audio_available": True,
            "history": {"sha256": "a" * 64}, "duration": 1,
            "configuration": {"provider": "local"}, "errors": {},
            "results": {"large": [{"id": 0, "text": "Texto sintético.", "inference_seconds": .2,
                "words": [{"start": 0, "end": 1, "text": " Texto sintético."}],
                "timings": {"server_elapsed_seconds": .3}}]},
            "analysis": {"state": "complete", "errors": {}, "inference_seconds": .4,
                "items": [{"chunk_id": 0, "start": 0, "end": 1, "text_state": "evaluated", "candidates": [],
                           "timings": {"analysis_server_elapsed_seconds": .7}}]}}


def test_evaluated_without_candidates_is_explicit_no_risk():
    report = normalize(raw())
    assert report["result"] == "sin_riesgo_detectado"
    assert report["signals"][0]["level"] is None
    assert report["signals"][0]["transcription_fragment"] == "Texto sintético."
    assert report["timings"]["processing_seconds"] == pytest.approx(.6)
    assert report["timings"]["total_elapsed_seconds"] == .7


@pytest.mark.parametrize("level,expected", [(1, 1), (2, 1), (3, 2), (4, 2), (5, 3), (6, 3), (7, 3)])
def test_levels_preserve_original_context_and_review(level, expected):
    source = raw()
    source["analysis"]["items"][0]["candidates"] = [{"matrix_level": level, "category": "Sintético",
        "context_flags": ["pregunta", "referencia_a_terceros"], "review": "discarded", "correction": None}]
    report = normalize(source)
    assert report["result"] == "riesgo_detectado"
    signal = report["signals"][0]
    assert signal["level"] == expected and signal["original_level"] == level
    assert signal["context_flags"] == ["pregunta", "referencia_a_terceros"]
    assert signal["review"] == "discarded"


@pytest.mark.parametrize("failure", ["transcription", "analysis", "unavailable", "disabled", "unfinished"])
def test_failures_never_become_global_no_risk(failure):
    source = raw()
    if failure == "transcription": source["errors"] = {"large": "error"}
    if failure == "analysis": source["analysis"]["errors"] = {"text": "error"}
    if failure == "unavailable": source["analysis"]["items"][0]["text_state"] = "unavailable"
    if failure == "disabled": source["analysis"]["state"] = "disabled"
    if failure == "unfinished": source["state"] = "processing"
    report = normalize(source)
    assert report["state"] == "partial" and report["result"] == "indeterminado"


def test_silence_is_not_evaluable():
    source = raw()
    source["analysis"]["items"] = []
    source["results"]["large"][0].update(text="", words=[])
    report = normalize(source)
    assert report["state"] == "not_evaluable" and report["result"] == "indeterminado"


def test_upload_failed_before_analysis_stays_indeterminate():
    source = raw()
    source["state"] = "partial"
    source["analysis"] = None
    report = normalize(source)
    assert report["state"] == "partial" and report["result"] == "indeterminado"


def test_malformed_analysis_is_rejected():
    source = raw()
    source["analysis"] = ["invalid"]
    with pytest.raises(ValueError): normalize(source)


def test_fragment_matches_interval_instead_of_entire_chunk():
    source = raw()
    source["results"]["large"][0]["words"] = [{"start": 0, "end": .4, "text": " pregunta"}, {"start": .5, "end": 1, "text": " respuesta"}]
    source["analysis"]["items"][0]["start"] = .5
    assert normalize(source)["signals"][0]["transcription_fragment"] == "respuesta"


@pytest.mark.parametrize("change", ["hash", "mapping", "matrix", "mode", "partial", "duration"])
def test_comparison_rejects_unmatched_or_failed_runs(change):
    a, b = normalize(raw()), normalize(raw())
    if change == "hash": b["input"]["sha256"] = "b" * 64
    if change == "mapping": b["configuration"]["mapping_sha256"] = "b" * 64
    if change == "matrix": b["configuration"]["analysis"]["matrix_sha256"] = "b" * 64
    if change == "mode": b["input"]["mode"] = "text_replay"
    if change == "partial": b["state"] = "partial"
    if change == "duration": b["input"]["duration_seconds"] = 2
    with pytest.raises(ValueError): compare([a, b])


def test_same_video_can_be_compared_and_input_unchanged():
    source = raw()
    before = copy.deepcopy(source)
    a, b = normalize(source), normalize(source)
    b["proposal"] = "api"
    output = compare([a, b])
    assert len(output["runs"]) == 2
    assert source == before


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), -1, True])
def test_nonfinite_or_negative_times_are_rejected(invalid):
    source = raw()
    source["analysis"]["inference_seconds"] = invalid
    with pytest.raises(ValueError): normalize(source)


def test_synthetic_example_is_current_contract():
    path = Path(__file__).resolve().parents[1] / "data/examples/output.json"
    example = json.loads(path.read_text())
    assert example["schema_version"] == "1.0"
    assert example["clinical_validation"] is False


def test_case_identity_is_preserved_and_legacy_normalization_is_stable():
    source = raw()
    source["case_id"] = "CASE-001"
    source["id"] = "different-session"
    assert normalize(source)["case_id"] == "CASE-001"
    del source["case_id"]
    assert normalize(source)["case_id"] == "different-session"
    del source["id"]
    assert normalize(source)["case_id"] == normalize(source)["case_id"]


def test_error_messages_keep_stage_and_do_not_collide():
    source = raw()
    source["errors"] = {"worker": "Transcripción fallida"}
    source["analysis"]["errors"] = {"worker": "Clasificación fallida"}
    report = normalize(source)
    assert report["errors"] == ["analysis.worker: Clasificación fallida", "transcription.worker: Transcripción fallida"]
    assert report["result"] == "indeterminado"


def test_missing_error_detail_has_explicit_message():
    source = raw()
    source["analysis"]["items"][0]["text_state"] = "unavailable"
    assert normalize(source)["errors"]


def test_failed_work_and_session_elapsed_are_counted():
    source = raw()
    source["timings"] = {"failed_transcription_seconds": .5, "total_elapsed_seconds": 2}
    report = normalize(source)
    assert report["timings"]["processing_seconds"] == pytest.approx(1.1)
    assert report["timings"]["total_elapsed_seconds"] == 2


@pytest.mark.parametrize("case_id", ["", " ", " leading", "trailing ", 123, "x" * 129])
def test_normalizer_rejects_invalid_explicit_case_identifier(case_id):
    source = raw()
    source["case_id"] = case_id
    with pytest.raises(ValueError, match="Identificador"):
        normalize(source)
