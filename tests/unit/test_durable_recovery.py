"""Caídas abruptas de procesos con audio sintético y estado local real."""
import hashlib
import json
import os
import subprocess
import sys
import wave
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from psycode_agent.audio_chunker import save_fragment
from psycode_agent.command_journal import CommandJournal
from psycode_agent.control import WebSocketControl
from psycode_agent.domain import Command
from psycode_agent.fragment_store import FragmentStore, FragmentStoreError
from psycode_agent.recovery import recover_local_state, recover_session

SOURCE = Path(__file__).resolve().parents[2] / "src"


def child(code, *args):
    result = subprocess.run([sys.executable, "-c", "import sys;sys.path.insert(0,sys.argv[1]);" + code,
                             str(SOURCE), *map(str, args)], capture_output=True, text=True, timeout=15)
    assert result.returncode == 77, result.stdout + result.stderr


@pytest.mark.parametrize("stage", ["wav", "manifest"])
def test_crash_reconciles_wav_and_manifest_with_original_identity(tmp_path, stage):
    sid = uuid4()
    child('''
import os
from pathlib import Path
from datetime import datetime, timezone
from uuid import UUID
from psycode_agent import audio_chunker as a
folder=Path(sys.argv[2])/sys.argv[3]
original_publish=a.publish_file
original_json=a.atomic_write_json
def publish(source,target):
    original_publish(source,target)
    if sys.argv[4]=='wav':os._exit(77)
def write(path,data):
    original_json(path,data)
    if sys.argv[4]=='manifest' and path.suffix=='.json':os._exit(77)
a.publish_file=publish;a.atomic_write_json=write
a.save_fragment(folder,'box-3',UUID(sys.argv[3]),0,b'\\x01\\x00'*16000,datetime(2026,1,2,3,4,5,123456,tzinfo=timezone.utc))
''', tmp_path, sid, stage)
    folder = tmp_path / str(sid)
    wav = folder / "000000.wav"
    original = wav.read_bytes()
    report = recover_session(folder)
    assert report["quarantined"] == 0
    metadata = json.loads((folder / "000000.json").read_text())
    assert metadata["session_id"] == str(sid)
    assert metadata["captured_at"] == "2026-01-02T03:04:05.123456Z"
    assert metadata["checksum_sha256"] == hashlib.sha256(original).hexdigest()
    assert wav.read_bytes() == original
    assert len(FragmentStore(tmp_path).pending()) == 1
    assert recover_session(folder)["recovered"] == 0


# Cortes antes/después del commit, al inicio y alrededor de dos publicaciones.
@pytest.mark.parametrize("sequence,seconds,after_commit", [
    (0, 1, False), (0, 5, False), (0, 10, False), (0, 10, True),
    (1, 2, False), (1, 9, True), (1, 10, False), (2, 2, False),
])
def test_process_crash_measures_maximum_inflight_audio_loss(tmp_path, sequence, seconds, after_commit):
    sid = uuid4()
    child('''
import os,threading,json,struct,time
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime, timezone
from uuid import UUID
from psycode_agent import audio_chunker as a,recovery as r
root=Path(sys.argv[2]);sid=UUID(sys.argv[3]);target=int(sys.argv[4]);seconds=int(sys.argv[5]);after=sys.argv[6]=='True'
class Output:
    count=0
    def read(self,size):
        self.count+=1
        (root/'produced_samples').write_text(str(self.count*16000))
        return struct.pack('<16000h',*[((self.count-1)*16000+i)%32768 for i in range(16000)])
    def close(self):pass
class Process:
    returncode=None
    stdout=Output()
    stdin=SimpleNamespace(close=lambda: None)
    def poll(self):return self.returncode
    def terminate(self):self.returncode=-15
    def wait(self,timeout=None):return self.returncode
original=r.atomic_write_json
def commit(path,data):
    hit=path.suffix=='.checkpoint' and data['sequence']==target and data['persisted_bytes']==seconds*32000
    if hit and not after:os._exit(77)
    original(path,data)
    if hit:os._exit(77)
r.atomic_write_json=commit
a.open_worker=lambda *args,**kwargs:Process()
first_tick = time.monotonic()
def read_pcm(stream):
    tick = first_tick + stream.count
    return tick, stream.read(32000)
a.read_pcm=read_pcm
config=SimpleNamespace(box_id='box-3',agent_state_root=str(root),chunk_duration=10,chunk_overlap=1,audio_v2=True,checkpoint_interval=1,min_free_bytes=1)
a.capture_audio(config,None,sid,datetime(2026,1,2,3,4,5,123456,tzinfo=timezone.utc),stop_event=threading.Event())
''', tmp_path, sid, sequence, seconds, after_commit)
    folder = tmp_path / "fragments" / str(sid)
    before = {p.name: p.read_bytes() for p in folder.glob("*.wav")}
    produced = int((tmp_path / "produced_samples").read_text())
    config = SimpleNamespace(box_id="box-3", agent_state_root=str(tmp_path))
    report = recover_local_state(config)
    assert report["quarantined"] == 0
    manifests = [json.loads(p.read_text()) for p in folder.glob("*.json")]
    end = max((m["temporal"]["session_end_sample"] for m in manifests), default=0)
    lost_samples = produced - end
    assert 0 <= lost_samples <= 2 * 16000, {"produced_samples": produced, "lost_samples": lost_samples}
    # Cada muestra conservada mantiene su offset original; no renumerar audio.
    for metadata in manifests:
        with wave.open(str(folder / metadata["filename"]), "rb") as wav:
            import struct
            samples = struct.unpack(f'<{wav.getnframes()}h', wav.readframes(wav.getnframes()))
        start = metadata["temporal"]["session_start_sample"]
        assert samples == tuple((start + i) % 32768 for i in range(len(samples)))
    assert all((folder / name).read_bytes() == content for name, content in before.items())
    assert recover_local_state(config)["recovered"] == 0
    print(json.dumps({"scenario": "process_crash", "produced_samples": produced,
                      "lost_samples": lost_samples, "lost_seconds": lost_samples / 16000}))


def test_corrupt_session_does_not_block_other_pending_sessions(tmp_path):
    first, healthy = uuid4(), uuid4()
    when = datetime.now(timezone.utc)
    for sid in (first, healthy):
        save_fragment(tmp_path / str(sid), "box-3", sid, 0, b"\0\0" * 16000, when)
    corrupted = tmp_path / str(first) / "000000.json"
    corrupted.write_text('{"broken":', encoding="utf-8")
    pending = FragmentStore(tmp_path).pending()
    assert [item["metadata"]["session_id"] for item in pending] == [str(healthy)]
    assert (tmp_path / str(first) / "quarantine" / corrupted.name).exists()
    assert (tmp_path / str(first) / "000000.wav").exists()
    with pytest.raises(FragmentStoreError, match="QUARANTINED"):
        FragmentStore(tmp_path).last_sequence(first)


def test_orphan_without_original_manifest_is_quarantined_without_inventing_dates(tmp_path):
    sid = uuid4()
    folder = tmp_path / str(sid)
    save_fragment(folder, "box-3", sid, 0, b"\0\0" * 16000, datetime.now(timezone.utc))
    (folder / "000000.json").unlink()
    original = (folder / "000000.wav").read_bytes()
    assert recover_session(folder)["quarantined"] == 1
    assert (folder / "quarantine" / "000000.wav").read_bytes() == original
    assert not (folder / "000000.json").exists()


def test_same_sequence_cannot_replace_published_bytes(tmp_path):
    sid, when = uuid4(), datetime.now(timezone.utc)
    save_fragment(tmp_path / str(sid), "box-3", sid, 0, b"\0\0" * 16000, when)
    original = (tmp_path / str(sid) / "000000.wav").read_bytes()
    with pytest.raises(RuntimeError, match="CONFLICT"):
        save_fragment(tmp_path / str(sid), "box-3", sid, 0, b"\1\0" * 16000, when)
    assert (tmp_path / str(sid) / "000000.wav").read_bytes() == original


def test_ack_is_durable_before_outbox_is_removed(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    config = SimpleNamespace(box_id="box-3", agent_state_root=str(tmp_path))
    command = Command(uuid4(), uuid4(), "box-3", "inicio", now, now + timedelta(minutes=1))
    journal = CommandJournal(tmp_path, "box-3")
    journal.prepare(command)
    journal.mark_executed(command, now)
    control = WebSocketControl(config)
    control._request = Mock(return_value={"command_id": str(command.command_id),
                                         "session": {"session_id": str(command.session_id)}})
    def crash(path):
        assert CommandJournal(tmp_path, "box-3").start_confirmed(command.session_id)
        raise OSError("synthetic crash before unlink")
    monkeypatch.setattr("psycode_agent.control.durable_unlink", crash)
    with pytest.raises(OSError):
        control.acknowledge("box-3", command.command_id, occurred_at=now)
    assert list(control._outbox.glob("*.json"))
    monkeypatch.undo()
    control.replay_acknowledgements()
    assert not list(control._outbox.glob("*.json"))
    assert journal.start_confirmed(command.session_id)


def test_corrupt_journal_never_authorizes_and_does_not_hide_other_sessions(tmp_path):
    now = datetime.now(timezone.utc)
    journal = CommandJournal(tmp_path, "box-3")
    first = Command(uuid4(), uuid4(), "box-3", "inicio", now, now + timedelta(minutes=1))
    healthy = Command(uuid4(), uuid4(), "box-3", "inicio", now, now + timedelta(minutes=1))
    for command in (first, healthy):
        journal.prepare(command)
        journal.mark_executed(command, now)
        journal.mark_acknowledged(command)
    path = journal._path(first.command_id)
    bad = json.loads(path.read_text())
    bad["occurred_at"] = "invalid"
    path.write_text(json.dumps(bad))
    journal.recover()
    assert not journal.start_confirmed(first.session_id)
    assert journal.start_confirmed(healthy.session_id)
    assert journal.has_quarantined

@pytest.mark.parametrize("damage", [b"", b"RIFF", b"corrupt audio"])
def test_damaged_wav_is_quarantined_without_blocking_other_sessions(tmp_path, damage):
    first, healthy = uuid4(), uuid4()
    for sid in (first, healthy):
        save_fragment(tmp_path / str(sid), "box-3", sid, 0, b"\0\0" * 16000, datetime.now(timezone.utc))
    wav = tmp_path / str(first) / "000000.wav"
    wav.write_bytes(damage)
    # Incluso si coincide el hash, la estructura WAV debe verificarse.
    path = wav.with_suffix(".json")
    metadata = json.loads(path.read_text())
    metadata["checksum_sha256"] = hashlib.sha256(damage).hexdigest()
    path.write_text(json.dumps(metadata))
    assert [p["metadata"]["session_id"] for p in FragmentStore(tmp_path).pending()] == [str(healthy)]
    assert wav.read_bytes() == damage


def test_disk_full_during_receipt_persistence_preserves_pending_bytes(tmp_path, monkeypatch):
    import errno
    from psycode_agent import filesystem
    sid = uuid4()
    folder = tmp_path / str(sid)
    metadata = save_fragment(folder, "box-3", sid, 0, b"\0\0" * 16000, datetime.now(timezone.utc))
    wav = folder / "000000.wav"
    original = wav.read_bytes()
    original_manifest = (folder / "000000.json").read_bytes()
    receipt = {"estado": "aceptado", "box": "box-3", "session_id": str(sid), "secuencia": 0,
               "formato": "wav", "checksum": metadata["checksum_sha256"], "size_bytes": len(original)}
    monkeypatch.setattr(filesystem.os, "fsync", Mock(side_effect=OSError(errno.ENOSPC, "synthetic full disk")))
    with pytest.raises(OSError) as error:
        FragmentStore(tmp_path).mark_accepted(folder / "000000.json", receipt)
    assert error.value.errno == errno.ENOSPC
    assert wav.read_bytes() == original
    assert (folder / "000000.json").read_bytes() == original_manifest
    monkeypatch.undo()
    # Si el temporal completo sobrevivió, su recibo idéntico se recupera.
    assert recover_session(folder)["quarantined"] == 0
    assert FragmentStore(tmp_path).pending() == []
    assert not wav.exists()


def test_invalid_published_manifest_preserves_checkpoint_evidence(tmp_path):
    from psycode_agent.recovery import CaptureCheckpoint
    sid = uuid4()
    when = datetime.now(timezone.utc)
    folder = tmp_path / str(sid)
    folder.mkdir()
    checkpoint = CaptureCheckpoint(folder, "box-3", sid, 0, when,
        chunk_samples=160000, overlap_samples=16000, audio_v2=True)
    checkpoint.append(b"\1\0" * 16000)
    checkpoint.close()
    save_fragment(folder, "box-3", sid, 0, b"\1\0" * 16000, when)
    metadata = json.loads((folder / "000000.json").read_text())
    metadata["checksum_sha256"] = "0" * 64
    (folder / "000000.json").write_text(json.dumps(metadata))
    assert recover_session(folder)["quarantined"] >= 1
    assert (folder / "quarantine" / ".000000.checkpoint").exists()
    assert (folder / "quarantine" / ".000000.pcm").read_bytes() == b"\1\0" * 16000

@pytest.mark.parametrize("stage", ["prepared", "executed", "outbox", "acknowledged"])
def test_process_crash_recovers_journal_and_ack_outbox(tmp_path, stage):
    sid, cid = uuid4(), uuid4()
    child('''
import os
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
from uuid import UUID
from psycode_agent import filesystem as fs
from psycode_agent.command_journal import CommandJournal
from psycode_agent.control import WebSocketControl
from psycode_agent.domain import Command
root=sys.argv[2];sid=UUID(sys.argv[3]);cid=UUID(sys.argv[4]);stage=sys.argv[5]
now=datetime(2026,1,2,3,4,5,123456,tzinfo=timezone.utc)
cmd=Command(cid,sid,'box-3','inicio',now,now+timedelta(minutes=1))
original=fs.durable_replace
def publish(source,destination):
    if destination.name==str(cid)+'.json' and destination.parent.name=='box-3':
        import json
        if json.loads(source.read_text())['state']==stage:os._exit(77)
    original(source,destination)
fs.durable_replace=publish
journal=CommandJournal(root,'box-3');journal.prepare(cmd);journal.mark_executed(cmd,now)
control=WebSocketControl(SimpleNamespace(box_id='box-3',agent_state_root=root))
def ack(*args):
    if stage=='outbox':os._exit(77)
    return {'command_id':str(cid),'session':{'session_id':str(sid)}}
control._request=ack
control.acknowledge('box-3',cid,occurred_at=now)
''', tmp_path, sid, cid, stage)
    journal = CommandJournal(tmp_path, "box-3")
    journal.recover()
    data = journal.get(cid)
    assert data["session_id"] == str(sid)
    assert data["state"] == ("executed" if stage == "outbox" else stage)
    assert journal.start_confirmed(sid) == (stage == "acknowledged")
    if stage in {"outbox", "acknowledged"}:
        control = WebSocketControl(SimpleNamespace(box_id="box-3", agent_state_root=str(tmp_path)))
        sent = []
        def acknowledge(kind, payload, expected):
            sent.append(payload)
            return {"command_id": str(cid), "session": {"session_id": str(sid)}}
        control._request = acknowledge
        control.replay_acknowledgements()
        assert journal.start_confirmed(sid)
        assert sent[0]["occurred_at"] == "2026-01-02T03:04:05.123456+00:00"
        assert not list(control._outbox.glob("*.json"))

@pytest.mark.parametrize("sequence,after_commit", [(0, False), (0, True), (1, False), (1, True)])
def test_fractional_checkpoint_crash_at_wav_boundary_preserves_audio(tmp_path, sequence, after_commit):
    sid = uuid4()
    child('''
import os,threading,struct,time
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime, timezone
from uuid import UUID
from psycode_agent import audio_chunker as a,recovery as r
root=Path(sys.argv[2]);sid=UUID(sys.argv[3]);target=int(sys.argv[4]);after=sys.argv[5]=='True'
class Output:
    samples=0
    def read(self,size):
        count=size//2;start=self.samples;self.samples+=count
        (root/'produced_samples').write_text(str(self.samples))
        return struct.pack('<'+str(count)+'h',*[(start+i)%32768 for i in range(count)])
    def close(self):pass
class Process:
    returncode=None
    stdout=Output()
    stdin=SimpleNamespace(close=lambda: None)
    def poll(self):return self.returncode
    def terminate(self):self.returncode=-15
    def wait(self,timeout=None):return self.returncode
original=r.atomic_write_json
def commit(path,data):
    hit=path.suffix=='.checkpoint' and data['sequence']==target and data['persisted_bytes']==320000
    if hit and not after:os._exit(77)
    original(path,data)
    if hit:os._exit(77)
r.atomic_write_json=commit
a.open_worker=lambda *args,**kwargs:Process()
first_tick = time.monotonic()
def read_pcm(stream):
    tick = first_tick + stream.samples / 16000
    return tick, stream.read(22400)
a.read_pcm=read_pcm
config=SimpleNamespace(box_id='box-3',agent_state_root=str(root),chunk_duration=10,chunk_overlap=1,audio_v2=True,checkpoint_interval=.7,min_free_bytes=1)
a.capture_audio(config,None,sid,datetime(2026,1,2,3,4,5,123456,tzinfo=timezone.utc),stop_event=threading.Event())
''', tmp_path, sid, sequence, after_commit)
    folder = tmp_path / "fragments" / str(sid)
    closed = {p.name: p.read_bytes() for p in folder.glob("*.wav")}
    produced = int((tmp_path / "produced_samples").read_text())
    report = recover_session(folder)
    assert report["quarantined"] == 0
    manifests = [json.loads(p.read_text()) for p in folder.glob("*.json")]
    end = max(m["temporal"]["session_end_sample"] for m in manifests)
    lost = produced - end
    assert 0 <= lost <= 32000
    assert all((folder / name).read_bytes() == raw for name, raw in closed.items())
    for m in manifests:
        with wave.open(str(folder / m["filename"]), "rb") as wav:
            import struct
            actual = struct.unpack(f'<{wav.getnframes()}h', wav.readframes(wav.getnframes()))
        start = m["temporal"]["session_start_sample"]
        assert actual == tuple((start + i) % 32768 for i in range(len(actual)))
    print(json.dumps({"checkpoint_interval": .7, "lost_samples": lost, "lost_seconds": lost / 16000}))

@pytest.mark.parametrize("mismatch", ["occurred_at", "last_sequence", "session_id", "error_code"])
def test_semantically_corrupt_ack_is_quarantined_before_network_and_other_sessions_sync(tmp_path, mismatch):
    from psycode_agent.filesystem import atomic_write_json
    now = datetime.now(timezone.utc)
    config = SimpleNamespace(box_id="box-3", agent_state_root=str(tmp_path))
    journal = CommandJournal(tmp_path, "box-3")
    commands = [Command(uuid4(), uuid4(), "box-3", "inicio", now, now + timedelta(minutes=1)) for _ in range(2)]
    control = WebSocketControl(config)
    for command in commands:
        journal.prepare(command)
        journal.mark_executed(command, now)
        data = dict(command_id=str(command.command_id), session_id=str(command.session_id),
                    success=True, occurred_at=now.isoformat())
        if command == commands[0]:
            data[mismatch] = {"occurred_at": (now + timedelta(seconds=1)).isoformat(),
                              "last_sequence": 0, "session_id": str(uuid4()),
                              "error_code": "AGENT_START_FAILED"}[mismatch]
        atomic_write_json(control._outbox / (str(command.command_id) + ".json"), data)
    sent = []
    def acknowledge(kind, data, expected):
        sent.append(data)
        return {"command_id": data["command_id"], "session": {"session_id": data["session_id"]}}
    control._request = acknowledge
    control.replay_acknowledgements()
    assert [data["command_id"] for data in sent] == [str(commands[1].command_id)]
    assert not journal.start_confirmed(commands[0].session_id)
    assert journal.start_confirmed(commands[1].session_id)
    assert (control._outbox / "quarantine" / (str(commands[0].command_id) + ".json")).exists()
