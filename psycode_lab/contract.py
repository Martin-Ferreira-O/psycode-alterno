"""Normalize both video backends without losing context or treating faults as safety."""
import hashlib
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError("Tiempo o nivel inválido")
    return value


def normalize(raw):
    if not isinstance(raw, dict):
        raise ValueError("La exportación debe ser un objeto JSON")
    mapping_bytes = (ROOT / "config/risk_mapping.json").read_bytes()
    mapping = json.loads(mapping_bytes)
    analysis = raw.get("analysis") or {}
    configuration = raw.get("configuration") or {}
    if not isinstance(analysis, dict) or not isinstance(configuration, dict):
        raise ValueError("Configuración o análisis inválido")
    backend = configuration.get("backend") or configuration.get("provider") or "local"
    proposal = "api" if backend in {"speechmatics", "speechmatics-jev"} else "local"
    chunks = raw.get("results", {}).get("large", [])
    items = analysis.get("items", [])
    signals = []
    for item in items:
        chunk = next((c for c in chunks if c["id"] == item["chunk_id"]), None)
        if chunk is None:
            raise ValueError("Intervalo sin fragmento de transcripción")
        start, end = number(item["start"]), number(item["end"])
        if end < start:
            raise ValueError("Intervalo invertido")
        words = [w for w in chunk.get("words", []) if start <= (w["start"] + w["end"]) / 2 < end]
        text = "".join(w["text"] for w in words).strip() if chunk.get("words") else chunk.get("text", "").strip()
        base = {"chunk_id": item["chunk_id"], "start_seconds": start, "end_seconds": end,
                "transcription_fragment": text, "speaker": item.get("speaker"),
                "role": item.get("role", "unknown"), "context_flags": item.get("context_flags", []),
                "processing_seconds": number(chunk.get("inference_seconds", 0)),
                "processing_scope": "transcription_chunk; analysis timed at report level"}
        if item.get("text_state") != "evaluated":
            signals.append({**base, "status": "error", "risk_type": None, "level": None})
        elif item.get("candidates"):
            for candidate in item["candidates"]:
                original = candidate["matrix_level"]
                rule = mapping["categories"].get(str(original))
                if rule is None or type(rule["level"]) is not int or rule["level"] not in {1, 2, 3}:
                    raise ValueError("Categoría sin conversión común válida")
                signals.append({**base, **rule, "status": "flagged", "original_level": original,
                                "category": candidate["category"], "source": candidate.get("source"),
                                "context_flags": candidate.get("context_flags", base["context_flags"]),
                                "review": candidate.get("review", "pending"),
                                "correction": candidate.get("correction"),
                                "score": candidate.get("score"), "score_kind": candidate.get("score_kind")})
        else:
            signals.append({**base, "status": "no_risk", "risk_type": "sin_riesgo_detectado", "level": None})
    transcription_seconds = sum(number(c.get("inference_seconds", 0)) for c in chunks)
    analysis_seconds = number(analysis.get("inference_seconds", 0))
    errors = []
    for scope, source in (("transcription", raw), ("analysis", analysis)):
        supplied = source.get("errors") or {}
        if isinstance(supplied, dict):
            errors.extend(f"{scope}.{stage}: {message or 'Fallo técnico sin detalle disponible.'}" for stage, message in supplied.items())
        elif isinstance(supplied, list) and all(isinstance(message, str) for message in supplied):
            errors.extend(f"{scope}: {message}" for message in supplied)
        else:
            raise ValueError("Formato de errores inválido")
    if any(s["status"] == "error" for s in signals) and not errors:
        errors.append("analysis: Uno o más fragmentos no pudieron evaluarse.")
    if not errors and (raw.get("state") in {"partial", "error", "failed"} or analysis.get("state") in {"partial", "error", "failed"}):
        errors.append("execution: Ejecución incompleta por fallo; detalle técnico no disponible en la exportación original.")
    errors = sorted(set(errors))
    transcription_seconds += number(raw.get("timings", {}).get("failed_transcription_seconds", 0))
    incomplete = (raw.get("state") != "complete" or analysis.get("state") != "complete"
                  or bool(errors) or any(s["status"] == "error" for s in signals))
    state = "partial" if incomplete else "complete" if signals else "not_evaluable"
    elapsed = [number(c.get("timings", {}).get("server_elapsed_seconds", 0)) for c in chunks]
    elapsed += [number(i.get("timings", {}).get("analysis_server_elapsed_seconds", 0)) for i in items]
    transcript = " ".join(c.get("text", "") for c in chunks if c.get("text"))
    case_id = raw.get("case_id")
    if case_id is None:
        case_id = raw.get("id")
    if case_id is None:
        # Legacy identity is stable across repeated normalization of the same export.
        digest = hashlib.sha256(json.dumps(raw, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        case_id = f"legacy-{digest}"
    if not isinstance(case_id, str) or not case_id.strip() or case_id != case_id.strip() or len(case_id) > 128:
        raise ValueError("Identificador del caso inválido")
    total_elapsed = raw.get("timings", {}).get("total_elapsed_seconds")
    total_elapsed = number(total_elapsed) if total_elapsed is not None else max(elapsed) if elapsed else None
    return {"schema_version": "1.0", "case_id": case_id, "proposal": proposal, "state": state,
            "result": "indeterminado" if incomplete or not signals else "riesgo_detectado" if any(s["status"] == "flagged" for s in signals) else "sin_riesgo_detectado",
            "input": {"mode": "video_file" if raw.get("audio_available", True) else "text_replay",
                      "sha256": raw.get("history", {}).get("sha256"),
                      "duration_seconds": number(raw.get("duration", 0))},
            "transcription": transcript, "signals": signals,
            "timings": {"processing_seconds": transcription_seconds + analysis_seconds,
                        "transcription_seconds": transcription_seconds, "analysis_seconds": analysis_seconds,
                        "total_elapsed_seconds": total_elapsed,
                        "scope": "processing=sum of backend work, includes API waits; total=server elapsed since session creation, excludes model preparation and supervisor response"},
            "errors": errors, "configuration": {"transcription": configuration,
                "analysis": analysis.get("configuration", {}), "mapping_version": mapping["version"],
                "mapping_sha256": hashlib.sha256(mapping_bytes).hexdigest()},
            "usage": analysis.get("usage", {}), "metrics": raw.get("metrics"),
            "experimental": True, "clinical_validation": False,
            "interpretation": "Señales para revisión profesional. Sin riesgo detectado no descarta riesgo clínico."}


def compare(reports):
    if len(reports) < 2:
        raise ValueError("Se necesitan al menos dos resultados")
    first = reports[0]
    digest = first["input"]["sha256"]
    if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("La comparación requiere hash SHA-256 del video original")
    for report in reports:
        if report["schema_version"] != "1.0" or report["state"] != "complete":
            raise ValueError("Solo se comparan ejecuciones completas del contrato 1.0")
        if report["input"]["mode"] != "video_file" or report["input"]["sha256"] != digest:
            raise ValueError("Usa el mismo video; no mezcles reclasificación de texto")
        if report["configuration"]["mapping_sha256"] != first["configuration"]["mapping_sha256"]:
            raise ValueError("Las conversiones de niveles deben ser idénticas")
        if report["configuration"]["analysis"].get("matrix_sha256") != first["configuration"]["analysis"].get("matrix_sha256"):
            raise ValueError("Las matrices deben ser idénticas")
        if abs(report["input"]["duration_seconds"] - first["input"]["duration_seconds"]) > .01:
            raise ValueError("Las duraciones de audio no coinciden")
    return {"schema_version": "1.0", "input_sha256": digest, "runs": [
        {"proposal": r["proposal"], "result": r["result"], "timings": r["timings"],
         "risk_counts": {str(level): sum(s["status"] == "flagged" and s["level"] == level for s in r["signals"]) for level in (1, 2, 3)},
         "metrics": r.get("metrics"), "usage": r.get("usage", {})} for r in reports],
        "interpretation": "Conteos de candidatos, no precisión clínica; pueden variar con la división en intervenciones. No establece un ganador."}
