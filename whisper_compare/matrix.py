"""Read the supplied OOXML matrix without modifying it or evaluating formulas."""
import hashlib
import json
from pathlib import Path
import unicodedata
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config" / "clinical_matrix.json"
NS = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


def import_matrix(path: Path) -> dict:
    sheets = []
    with zipfile.ZipFile(path) as archive:
        strings = []
        if "xl/sharedStrings.xml" in archive.namelist():
            strings = ["".join(n.text or "" for n in si.findall(".//s:t", NS))
                       for si in ET.fromstring(archive.read("xl/sharedStrings.xml"))]
        relationships = {r.attrib["Id"]: r.attrib["Target"] for r in
                         ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))}
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        for sheet in workbook.findall("s:sheets/s:sheet", NS):
            relation = sheet.attrib["{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"]
            target = relationships[relation]
            target = target.lstrip("/") if target.startswith("/") else "xl/" + target
            rows = []
            for row in ET.fromstring(archive.read(target)).findall(".//s:sheetData/s:row", NS):
                cells = {}
                for cell in row.findall("s:c", NS):
                    if cell.find("s:f", NS) is not None:
                        raise ValueError("La matriz debe contener valores, no fórmulas")
                    value = cell.find("s:v", NS)
                    value = value.text if value is not None else "".join(t.text or "" for t in cell.findall(".//s:t", NS))
                    if cell.get("t") == "s" and value:
                        value = strings[int(value)]
                    if value:
                        cells[cell.attrib["r"]] = value
                if cells:
                    rows.append({"row": int(row.attrib["r"]), "cells": cells})
            sheets.append({"name": sheet.attrib["name"], "rows": rows})
    expected = {"Gradiente clínico", "Frases y lenguaje", "Características NLP",
                "Lenguaje profesional", "Evidencia y fuentes", "Reglas de uso"}
    if {s["name"] for s in sheets} != expected:
        raise ValueError("Las seis hojas esperadas no están presentes")
    gradient = next(s for s in sheets if s["name"] == "Gradiente clínico")
    categories = []
    for row in gradient["rows"][1:]:
        n, cells = row["row"], row["cells"]
        raw_level = cells.get(f"A{n}")
        if raw_level is None and n != 4:
            raise ValueError("Nivel ausente no reconocido")
        level = int(raw_level) if raw_level is not None else 2
        categories.append({"id": f"matrix-{level}", "level": level,
                           "name": cells[f"B{n}"], "description": cells[f"C{n}"],
                           "examples": cells[f"D{n}"], "limitation": cells[f"E{n}"],
                           "source": {"sheet": gradient["name"], "row": n}})
    if [c["level"] for c in categories] != list(range(8)):
        raise ValueError("Gradiente inesperado")
    return {"schema_version": 1, "source_file": unicodedata.normalize("NFC", path.name),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "sheets": sheets,
            "categories": categories,
            "amendments": [{"cell": "'Gradiente clínico'!A4", "original": None,
                            "interpreted": 2, "reason": "Equivalencia explícita en Frases y lenguaje, fila 4, y Lenguaje profesional, fila 3."}],
            "frequency": "No determinado", "clinical_validation": "Pendiente"}


def load_matrix() -> dict:
    return json.loads(CONFIG.read_text(encoding="utf-8"))


if __name__ == "__main__":
    candidates = [p for p in ROOT.glob("*.xlsx") if unicodedata.normalize("NFC", p.stem) == "Matriz lenguaje ideación suicida"]
    if len(candidates) != 1:
        raise SystemExit("Se requiere una única Matriz lenguaje ideación suicida.xlsx")
    data = import_matrix(candidates[0])
    CONFIG.parent.mkdir(exist_ok=True)
    CONFIG.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("Matriz importada: 6 hojas, 8 categorías, 1 omisión documentada.")
