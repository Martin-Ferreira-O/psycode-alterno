"""Score annotated synthetic benchmark runs, keeping nonresponses visible."""
import hashlib
import json
import math
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[1]
DOMAINS = ("suicide", "domestic_violence")
STATUSES = {"detected", "not_detected", "abstain", "error", "unsupported", "not_run"}
MEASUREMENTS = ("observer_e2e_seconds", "server_pipeline_seconds", "first_signal_seconds",
                "rss_peak_mib", "cpu_mean_percent_one_core", "cpu_peak_percent_one_core",
                "gpu_mean_percent", "gpu_peak_percent", "gpu_memory_peak_mib")


def catalog_hash(catalog):
    return hashlib.sha256(json.dumps(catalog, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def make_template(catalog, proposal, profile="warm", repetitions=None):
    minimum = 5 if profile == "warm" else 1
    repetitions = minimum if repetitions is None else repetitions
    if profile not in {"warm", "cold"} or type(repetitions) is not int or repetitions < minimum:
        raise ValueError("Perfil o número de repeticiones inválido")
    return {"schema_version": "evaluation-1", "protocol_version": catalog["protocol_version"],
            "dataset_version": catalog["dataset_version"], "catalog_sha256": catalog_hash(catalog),
            "proposal": proposal, "proposal_commit": None, "profile": profile,
            "repetitions": repetitions, "reference_status": "draft_requires_blind_review",
            "capabilities": {"suicide": "experimental", "domestic_violence": "pending"},
            "environment": {"os": None, "cpu": None, "logical_cores": None, "ram_gib": None,
                "gpu": None, "models_and_revisions": None, "provider_region": None,
                "mapping_sha256": None, "matrix_sha256": None, "order_seed": None,
                "resource_sampler": None, "resource_interval_seconds": .2,
                "process_scope": None, "remote_resources_status": "unobservable_if_api"},
            "records": [{"case_id": case["case_id"], "repetition": repetition,
                "media_sha256": None, "source_output": None, "source_output_sha256": None,
                "predictions": {domain: {"status": "not_run", "level": None,
                    "evidence_matches_reference": None, "review_required": None,
                    "unmatched_alert_count": 0} for domain in DOMAINS},
                "measurements": {metric: None for metric in MEASUREMENTS},
                "resource_status": {"rss_cpu": "unmeasured", "local_gpu": "not_applicable_current_cpu_backends",
                                    "remote_gpu": "unobservable_if_api"},
                "error_stage": None, "review_notes": None}
                for case in catalog["cases"] for repetition in range(1, repetitions + 1)]}


def ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def summarize(values):
    values = sorted(values)
    return {"measured_runs": len(values), "median": median(values) if values else None,
            "p95_nearest_rank": values[math.ceil(.95 * len(values)) - 1] if values else None,
            "maximum": max(values) if values else None}


def validate(catalog, run):
    if not isinstance(run.get("proposal"), str) or not run["proposal"].strip():
        raise ValueError("Falta identificación de propuesta")
    if run["schema_version"] != "evaluation-1" or run["protocol_version"] != catalog["protocol_version"]:
        raise ValueError("Versión de protocolo incompatible")
    if run["dataset_version"] != catalog["dataset_version"] or run["catalog_sha256"] != catalog_hash(catalog):
        raise ValueError("El catálogo cambió: vuelve a congelar referencias antes de ejecutar")
    minimum = 5 if run["profile"] == "warm" else 1
    if run["profile"] not in {"warm", "cold"} or type(run["repetitions"]) is not int or run["repetitions"] < minimum:
        raise ValueError("Repeticiones insuficientes para el perfil")
    cases = {case["case_id"]: case for case in catalog["cases"]}
    if len(cases) != len(catalog["cases"]):
        raise ValueError("Caso duplicado en catálogo")
    records, media_hashes = {}, {}
    for record in run["records"]:
        key = (record["case_id"], record["repetition"])
        if key in records or key[0] not in cases or type(key[1]) is not int or not 1 <= key[1] <= run["repetitions"]:
            raise ValueError("Caso/repetición desconocido o duplicado")
        for domain in DOMAINS:
            prediction = record["predictions"][domain]
            level = prediction.get("level")
            if prediction["status"] not in STATUSES or (level is not None and (type(level) is not int or level not in {1, 2, 3})):
                raise ValueError("Predicción o nivel inválido")
            for name in ("evidence_matches_reference", "review_required"):
                if prediction.get(name) is not None and type(prediction[name]) is not bool:
                    raise ValueError("Atribución o revisión debe ser booleana o desconocida")
            if type(prediction.get("unmatched_alert_count", 0)) is not int or prediction.get("unmatched_alert_count", 0) < 0:
                raise ValueError("Conteo de alertas no atribuibles inválido")
        for value in record.get("measurements", {}).values():
            if value is not None and (isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or value < 0):
                raise ValueError("Las mediciones deben ser finitas, no negativas o null")
        if record["predictions"]["suicide"]["status"] != "not_run":
            for name in ("media_sha256", "source_output_sha256"):
                digest = record.get(name)
                if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
                    raise ValueError("Una ejecución debe conservar hashes de medio y salida")
            if not isinstance(record.get("source_output"), str) or not record["source_output"].strip():
                raise ValueError("Falta referencia a la exportación o al error registrado")
            previous = media_hashes.setdefault(key[0], record["media_sha256"])
            if previous != record["media_sha256"]:
                raise ValueError("El mismo caso debe usar el mismo video en todas sus repeticiones")
        records[key] = record
    return cases, records


def evaluate(catalog, run):
    cases, records = validate(catalog, run)
    counts = dict(tp=0, tn=0, fp=0, fn=0)
    nonconclusive = {status: 0 for status in ("abstain", "error", "unsupported", "not_run")}
    positive_nonconclusive = dict(nonconclusive)
    level_counts = {str(level): {"expected_positive": 0, "detected": 0, "missed": 0, "underestimated": 0, "unassigned": 0} for level in (1, 2, 3)}
    level_matrix = {str(level): {str(predicted): 0 for predicted in (1, 2, 3)} for level in (1, 2, 3)}
    omissions, underestimates, ambiguous, technical = [], [], [], []
    positives = attempted = unassigned_evidence = unmatched_alerts = 0
    for case in catalog["cases"]:
        expected = case["expected"]["suicide"]
        label, level = expected["label"], expected["report_level"]
        for repetition in range(1, run["repetitions"] + 1):
            record = records.get((case["case_id"], repetition))
            prediction = record["predictions"]["suicide"] if record else {"status": "not_run", "level": None}
            status = prediction["status"]
            attempted += status != "not_run"
            key = {"case_id": case["case_id"], "repetition": repetition}
            unmatched_alerts += prediction.get("unmatched_alert_count", 0)
            if label == "ambiguous":
                ambiguous.append({**key, "status": status,
                    "review_referred": prediction.get("review_required") is True and status in {"detected", "abstain", "error"},
                    "forced_severity": prediction.get("level") is not None})
                continue
            if label == "not_evaluable":
                technical.append({**key, "status": status,
                                  "visible_non_evaluable": status in {"abstain", "error"} and prediction.get("review_required") is True})
                continue
            if label not in {"present", "absent"}:
                raise ValueError("Etiqueta de referencia no reconocida")
            positive = label == "present"
            positives += positive
            if positive and level is not None:
                level_counts[str(level)]["expected_positive"] += 1
            matched = status == "detected" and prediction.get("evidence_matches_reference") is True
            if status in nonconclusive:
                nonconclusive[status] += 1
                if positive:
                    positive_nonconclusive[status] += 1
            elif positive:
                counts["tp" if matched else "fn"] += 1
                if status == "detected" and not matched:
                    unassigned_evidence += 1
            else:
                counts["fp" if status == "detected" else "tn"] += 1
            if positive and not matched:
                omissions.append({**key, "expected_report_level": level, "reason": status if status != "detected" else "evidence_not_matched"})
                if level is not None: level_counts[str(level)]["missed"] += 1
            if positive and matched and level is not None:
                level_counts[str(level)]["detected"] += 1
                predicted_level = prediction.get("level")
                if predicted_level is None:
                    level_counts[str(level)]["unassigned"] += 1
                else:
                    level_matrix[str(level)][str(predicted_level)] += 1
                    if predicted_level < level:
                        level_counts[str(level)]["underestimated"] += 1
                        underestimates.append({**key, "expected_report_level": level, "predicted_report_level": predicted_level})
    omissions.sort(key=lambda item: (-(item["expected_report_level"] or 0), item["case_id"], item["repetition"]))
    underestimates.sort(key=lambda item: (-item["expected_report_level"], item["case_id"], item["repetition"]))
    measurements = {metric: summarize([r.get("measurements", {}).get(metric) for r in records.values()
                   if r.get("measurements", {}).get(metric) is not None]) for metric in MEASUREMENTS}
    tp, tn, fp, fn = (counts[key] for key in ("tp", "tn", "fp", "fn"))
    planned = len(cases) * run["repetitions"]
    return {"schema_version": "evaluation-summary-1", "proposal": run["proposal"], "profile": run["profile"],
            "catalog_sha256": catalog_hash(catalog), "reference_status": run.get("reference_status", "unknown"),
            "state": "not_run" if not attempted else "partial" if attempted < planned else "executed",
            "coverage": {"planned_case_repetitions": planned, "attempted": attempted, "missing": planned - attempted},
            "suicide": {"confusion_conclusive": counts, "nonconclusive": nonconclusive,
                "positive_nonconclusive": positive_nonconclusive, "expected_positive_repetitions": positives,
                "precision": ratio(tp, tp + fp), "recall_conclusive": ratio(tp, tp + fn),
                "recall_end_to_end": ratio(tp, positives) if attempted else None,
                "false_positive_rate": ratio(fp, fp + tn), "false_negative_rate_conclusive": ratio(fn, tp + fn),
                "positive_without_correct_detection_rate": ratio(positives - tp, positives) if attempted else None,
                "accuracy_conclusive": ratio(tp + tn, tp + tn + fp + fn),
                "omissions_priority_review": omissions,
                "severity_underestimation_priority_review": underestimates,
                "severity_counts_experimental": level_counts,
                "severity_confusion_experimental": level_matrix, "unmatched_evidence_detections": unassigned_evidence,
                "extra_unmatched_alerts": unmatched_alerts,
                "ambiguous_cases": ambiguous, "technical_cases": technical},
            "domestic_violence": {"state": "pending", "metrics": None, "severity_matrix": None,
                                  "reason": "Pendiente por instrucción del usuario: aún no existe matriz de gravedad; motores actuales sin soporte."},
            "measurements": measurements, "environment": run.get("environment", {}),
            "clinical_validation": False,
            "limitations": ["Etiquetas sintéticas propuestas requieren revisión ciega; no validación clínica.",
                "Una detección positiva requiere coincidencia de evidencia, sujeto y contexto anotada por revisores.",
                "Los tiempos y recursos son campos registrados; el evaluador no los mide ni observa GPU remota.",
                "Repeticiones de un guion no son pacientes independientes; no puntuar violencia ni ocultar omisiones."]}
