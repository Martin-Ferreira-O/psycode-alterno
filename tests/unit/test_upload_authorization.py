"""Los uploads recuperados también necesitan un inicio confirmado durable."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from psycode_agent.audio_chunker import save_fragment
from psycode_agent.command_journal import CommandJournal
from psycode_agent.domain import Command
from psycode_agent.fragment_store import FragmentStore
from psycode_agent.upload_queue import UploadQueue


@pytest.mark.parametrize("state", [None, "prepared", "executed", "acknowledged"])
def test_recovery_upload_requires_confirmed_start_for_its_own_session(tmp_path, state):
    now = datetime.now(timezone.utc) - timedelta(seconds=5)
    config = SimpleNamespace(box_id="box-3", agent_state_root=str(tmp_path), autonomous=True, max_retries=3)
    journal = CommandJournal(tmp_path, config.box_id)
    session = uuid4()
    command = Command(uuid4(), session, config.box_id, "inicio", now, now + timedelta(minutes=1))
    # Un inicio de otra sesión no habilita este WAV.
    other = Command(uuid4(), uuid4(), config.box_id, "inicio", now, now + timedelta(minutes=1))
    journal.prepare(other)
    journal.mark_executed(other, now)
    journal.mark_acknowledged(other)
    if state:
        journal.prepare(command)
        if state != "prepared":
            journal.mark_executed(command, now)
        if state == "acknowledged":
            journal.mark_acknowledged(command)
    folder = tmp_path / "fragments" / str(session)
    temporal = dict(session_start_sample=0, session_end_sample=16000, new_audio_start_sample=0,
                 sample_rate=16000, chunk_samples=160000, overlap_samples=16000)
    metadata = save_fragment(folder, config.box_id, session, 0, b"\0\0" * 16000, now, temporal)
    audio = folder / "000000.wav"
    original = audio.read_bytes()
    client = Mock(config=config)
    client.upload_fragment.return_value = dict(estado="aceptado", box=config.box_id, session_id=str(session),
        secuencia=0, formato="wav", checksum=metadata["checksum_sha256"], size_bytes=len(original))
    store = FragmentStore(tmp_path / "fragments")
    assert UploadQueue(store, client).process_pending() == (1 if state == "acknowledged" else 0)
    if state == "acknowledged":
        assert not audio.exists()
    else:
        client.upload_fragment.assert_not_called()
        assert audio.read_bytes() == original
        assert store.pending()[0]["metadata"]["attempts"] == 0
