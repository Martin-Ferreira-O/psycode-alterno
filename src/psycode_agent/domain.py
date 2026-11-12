"""DTO de transporte; independiente del servidor."""
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

@dataclass(frozen=True)
class Command:
    command_id: UUID
    session_id: UUID
    box: str
    kind: str
    scheduled_start: datetime
    scheduled_end: datetime
    audio_chunk_duration: int | None = None
    audio_chunk_overlap: int | None = None
