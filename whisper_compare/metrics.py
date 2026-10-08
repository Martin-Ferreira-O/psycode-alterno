"""Reference-based metrics. No model output is ever rewritten."""
import unicodedata


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFC", text).lower()
    return " ".join("".join(" " if unicodedata.category(c).startswith("P") else c
                            for c in text).split())


def distance(reference: str, hypothesis: str) -> int:
    # Exact Levenshtein without a quadratic Python character matrix.
    from rapidfuzz.distance import Levenshtein
    return Levenshtein.distance(reference, hypothesis)


def evaluate(reference: str, hypothesis: str) -> dict:
    ref, hyp = normalize(reference), normalize(hypothesis)
    if not ref:
        raise ValueError("La referencia debe contener texto, no solo puntuación.")
    # RapidFuzz's editops avoids quadratic Python work on full interviews.
    from rapidfuzz.distance import Levenshtein
    ops = Levenshtein.editops(ref.split(), hyp.split())
    counts = {"substitutions": 0, "deletions": 0, "insertions": 0}
    names = {"replace": "substitutions", "delete": "deletions", "insert": "insertions"}
    for op in ops:
        counts[names[op.tag]] += 1
    errors = sum(counts.values())
    return {**counts, "errors": errors, "reference_words": len(ref.split()),
            "wer": errors / len(ref.split()), "cer": distance(ref, hyp) / len(ref),
            "normalization": "NFC, minúsculas, puntuación como espacios, espacios compactados; conserva tildes y repeticiones; CER incluye espacios"}
