"""Audio coordinates shared by use cases and adapters, without model imports."""
from dataclasses import dataclass

RATE = 16000


@dataclass(frozen=True)
class Chunk:
    id: int
    start: int
    end: int
    context_start: int
