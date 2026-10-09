import copy
import json
from pathlib import Path
import pytest
from psycode_lab.evaluation import make_template, evaluate


def catalog():
    def case(id, label, level=None):
        return {"case_id": id, "expected": {"suicide": {"label": label, "report_level": level},
            "domestic_violence": {"label": "absent", "report_level": None}}}
    return {"protocol_version": "comparison-1", "dataset_version": "test-synthetic",
            "cases": [case("P1", "present", 3), case("P2", "present", 1),
                      case("N1", "absent"), case("N2", "absent"),
                      case("P3", "present", 3), case("P4", "present", 2),
                      case("A1", "ambiguous"), case("T1", "not_evaluable")]}


def observed():
    run = make_template(catalog(), "synthetic-double", "cold")
    outcomes = ["detected", "not_detected", "detected", "not_detected", "error", "abstain", "not_detected", "not_detected"]
    for index, (record, status) in enumerate(zip(run["records"], outcomes)):
        record.update(media_sha256="a" * 64, source_output_sha256="b" * 64, source_output="results/synthetic.json")
        record["predictions"]["suicide"].update(status=status, evidence_matches_reference=index == 0,
                                                 level=2 if index == 0 else None, review_required=False)
    return run


def test_hand_calculated_confusion_and_conservative_recall():
    report = evaluate(catalog(), observed())
    domain = report["suicide"]
    assert domain["confusion_conclusive"] == {"tp": 1, "tn": 1, "fp": 1, "fn": 1}
    assert domain["precision"] == .5 and domain["recall_conclusive"] == .5
    assert domain["false_positive_rate"] == .5 and domain["false_negative_rate_conclusive"] == .5
    assert domain["recall_end_to_end"] == .25
    assert domain["positive_without_correct_detection_rate"] == .75
    assert domain["positive_nonconclusive"]["error"] == 1
    assert domain["positive_nonconclusive"]["abstain"] == 1
    assert domain["omissions_priority_review"][0]["case_id"] == "P3"
    assert domain["severity_underestimation_priority_review"] == [{"case_id": "P1", "repetition": 1, "expected_report_level": 3, "predicted_report_level": 2}]


def test_missing_positive_is_visible_in_denominator():
    run = observed()
    run["records"] = [r for r in run["records"] if r["case_id"] != "P4"]
    report = evaluate(catalog(), run)
    assert report["state"] == "partial" and report["coverage"]["missing"] == 1
    assert report["suicide"]["recall_end_to_end"] == .25
    assert report["suicide"]["positive_nonconclusive"]["not_run"] == 1


def test_unmatched_evidence_cannot_become_a_true_positive():
    run = observed()
    run["records"][0]["predictions"]["suicide"]["evidence_matches_reference"] = False
    report = evaluate(catalog(), run)
    assert report["suicide"]["confusion_conclusive"]["tp"] == 0
    assert report["suicide"]["confusion_conclusive"]["fn"] == 2
    assert report["suicide"]["unmatched_evidence_detections"] == 1


def test_ambiguous_and_technical_absence_are_workflow_failures_not_true_negatives():
    report = evaluate(catalog(), observed())
    assert report["suicide"]["ambiguous_cases"][0]["review_referred"] is False
    assert report["suicide"]["technical_cases"][0]["visible_non_evaluable"] is False
    assert report["suicide"]["confusion_conclusive"]["tn"] == 1


def test_zero_denominator_and_unmeasured_resources_stay_null():
    report = evaluate(catalog(), make_template(catalog(), "not-run", "cold"))
    assert report["state"] == "not_run"
    assert report["suicide"]["precision"] is None and report["suicide"]["recall_end_to_end"] is None
    assert report["measurements"]["rss_peak_mib"]["median"] is None
    assert report["domestic_violence"]["metrics"] is None


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), -1, True])
def test_invalid_resource_values_are_rejected(invalid):
    run = observed()
    run["records"][0]["measurements"]["rss_peak_mib"] = invalid
    with pytest.raises(ValueError): evaluate(catalog(), run)


def test_different_catalog_and_duplicate_runs_are_rejected():
    run = observed()
    changed = copy.deepcopy(catalog())
    changed["cases"][0]["expected"]["suicide"]["report_level"] = 1
    with pytest.raises(ValueError): evaluate(changed, run)
    run["records"].append(copy.deepcopy(run["records"][0]))
    with pytest.raises(ValueError): evaluate(catalog(), run)


def test_measured_zero_is_not_the_same_as_missing():
    run = observed()
    run["records"][0]["measurements"]["cpu_mean_percent_one_core"] = 0
    report = evaluate(catalog(), run)
    assert report["measurements"]["cpu_mean_percent_one_core"]["measured_runs"] == 1
    assert report["measurements"]["cpu_mean_percent_one_core"]["median"] == 0


def test_warm_minimum_repetitions_are_enforced():
    with pytest.raises(ValueError): make_template(catalog(), "test", "warm", 4)
    assert len(make_template(catalog(), "test")["records"]) == 40


def test_real_catalog_covers_levels_and_keeps_domestic_violence_pending():
    root = Path(__file__).resolve().parents[1]
    data = json.loads((root / "protocol/cases.synthetic.json").read_text())
    assert len(data["cases"]) == 32
    assert {case["expected"]["suicide"]["report_level"] for case in data["cases"]} == {None, 1, 2, 3}
    assert all(case["synthetic"] for case in data["cases"])
    assert all(case["expected"]["domestic_violence"]["report_level"] is None for case in data["cases"])
