"""Provider-independent contracts used at the composition boundary."""
from pathlib import Path
from typing import Protocol

from .audio import Chunk


class Transcriptor(Protocol):
    def transcribe(self, path: Path, chunk: Chunk) -> dict: ...


class AnalizadorDeSenales(Protocol):
    def analyze(self, job: dict) -> dict: ...
